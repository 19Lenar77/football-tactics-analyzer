from datetime import datetime
import re
from bs4 import BeautifulSoup
import cv2
from ddgs import DDGS
import numpy as np
import pandas as pd
import requests
from sklearn.cluster import KMeans
from ultralytics import YOLO
import yt_dlp


def extract_match_from_input(user_input):
  """Извлекает дату и две команды из URL страницы статистики или скопированной строки."""
  raw_text = user_input.strip()

  if raw_text.startswith("http://") or raw_text.startswith("https://"):
    print(f"Читаем данные матча со страницы: {raw_text}")
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )
    }
    resp = requests.get(raw_text, headers=headers, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    title_text = soup.title.string if soup.title else ""
    og_title = soup.find("meta", property="og:title")
    og_text = (
        og_title["content"] if og_title and og_title.get("content") else ""
    )
    raw_text = f"{og_text} | {title_text}"

  date_match = re.search(
      r"(\d{4}-\d{2}-\d{2})|(\d{2}[./]\d{2}[./]\d{4})", raw_text
  )
  if not date_match:
    raise ValueError(
        "Не удалось найти дату матча. Вставьте ссылку на конкретный матч или"
        " строку вида '26.10.2024 Реал Мадрид - Барселона'."
    )

  found_date = date_match.group(0)
  if "-" in found_date:
    date_str = found_date
  else:
    clean_d = found_date.replace("/", ".")
    date_str = datetime.strptime(clean_d, "%d.%m.%Y").strftime("%Y-%m-%d")

  text_no_date = raw_text.replace(found_date, "")
  text_clean = re.sub(r"\b\d{1,2}:\d{2}\b", "", text_no_date)
  text_clean = re.sub(r"\b\d+\s*[-:]\s*\d+\b", "", text_clean).strip()

  parts = re.split(r"\s+(?:-|—|–|vs\.?|VS\.?|\|)\s+", text_clean)
  if len(parts) < 2:
    parts = re.split(r"[-—–]", text_clean)
  if len(parts) < 2:
    raise ValueError(
        "Не удалось выделить две команды. Вставьте строку вида 'Команда 1 -"
        " Команда 2 ДД.ММ.ГГГГ'."
    )

  team1 = re.sub(r"[^\w\sа-яА-ЯёЁ-]", "", parts[0]).strip()
  team2 = re.sub(r"[^\w\sа-яА-ЯёЁ-]", "", parts[1]).strip()

  print(f"Распознано: '{team1}' против '{team2}' | Дата: {date_str}")
  return team1, team2, date_str


def search_matches(user_input):
  t1, t2, date_str = extract_match_from_input(user_input)
  dt = datetime.strptime(date_str, "%Y-%m-%d")
  year = dt.strftime("%Y")
  date_ru = dt.strftime("%d.%m.%Y")

  t1_short = t1.split()[0] if len(t1.split()) > 1 else t1
  t2_short = t2.split()[0] if len(t2.split()) > 1 else t2

  bad_words = [
      "live score",
      "livescore",
      "simulation",
      "fifa",
      "efootball",
      "pes",
      "fc 24",
      "fc 25",
      "fc 26",
      "highlights",
      "обзор",
      "прогноз",
      "ставка",
      "смотреть онлайн прямой эфир",
  ]

  found = []
  print(f"Глобальный анонимный поиск по всему вебу: {t1} — {t2} ({year})...")

  # 1. Поиск на YouTube; оставляем только записи длительностью от 35 минут.
  ydl_opts = {
      "quiet": True,
      "extract_flat": False,
      "ignoreerrors": True,
      "noplaylist": True,
  }
  yt_queries = list(dict.fromkeys([
      f"ytsearch10:{team1} vs {team2} {year} full match"
      for team1, team2 in ((t1, t2), (t1_short, t2_short))
  ]))
  with yt_dlp.YoutubeDL(ydl_opts) as ydl:
    for q in yt_queries:
      try:
        info = ydl.extract_info(q, download=False)
        for entry in (info or {}).get("entries", []):
          if not entry:
            continue
          title = entry.get("title", "")
          dur = entry.get("duration", 0)
          url = entry.get("webpage_url")
          searchable_text = " ".join(
              str(entry.get(field) or "")
              for field in ("title", "description", "webpage_url")
          ).lower()
          if any(w in searchable_text for w in bad_words):
            continue
          if dur and dur >= 2100 and url:
            found.append({
                "source": "YouTube",
                "title": title,
                "info": f"{round(dur / 60)} мин",
                "url": url,
            })
      except Exception:
        continue

  # 2. Поиск по открытым видеоплатформам и футбольным архивам.
  platforms = [
      "vk.com",
      "vkvideo.ru",
      "ok.ru",
      "rutube.ru",
      "dailymotion.com",
      "fullmatchsports.cc",
      "soccercatch.com",
      "footyfull.com",
      "footballia.net",
  ]
  match_phrases = (
      '"full match" OR "full replay" OR "1st half" OR "полный матч" OR "1 тайм"'
  )
  web_queries = [
      f'"{team1}" "{team2}" {year} {match_phrases} site:{platform}'
      for team1, team2 in ((t1, t2), (t1_short, t2_short))
      for platform in platforms
  ]
  web_queries.append(
      f'"{t1_short}" "{t2_short}" "{date_ru}" видео полный матч'
  )

  try:
    with DDGS() as ddgs:
      for wq in web_queries:
        try:
          for r in ddgs.text(wq, max_results=10):
            title = r.get("title", "")
            url = r.get("href", "")
            searchable_text = " ".join(
                str(r.get(field) or "") for field in ("title", "body", "href")
            ).lower()
            if not url or any(w in searchable_text for w in bad_words):
              continue
            found.append({
                "source": "Web/Archive",
                "title": title,
                "info": "Архив / Видеохостинг",
                "url": url,
            })
        except Exception as e:
          print(f"Примечание по веб-поиску ({wq}): {e}")
  except Exception as e:
    print(f"Примечание по веб-поиску: {e}")

  unique = {v["url"]: v for v in found}.values()
  if not unique:
    print(
        "По этому матчу полные записи в открытом доступе не найдены (возможно,"
        " лига блокирует архивы)."
    )
    print(
        "Совет: найдите матч вручную на VK Видео, OK.ru или FullMatchSports и"
        " передайте ссылку напрямую в download_video('ссылка')."
    )
  else:
    for i, v in enumerate(unique, 1):
      print(f"{i}. [{v['source']}] {v['title']} ({v['info']})")
      print(f"   URL: {v['url']}")

def download_video(video_url):
  ydl_down = {
      "format": "best[height<=720][ext=mp4]/best[height<=720]/best",
      "outtmpl": "match.mp4",
      "overwrites": True,
      "extractor_args": {"youtube": {"player_client": ["android", "web"]}},
  }
  with yt_dlp.YoutubeDL(ydl_down) as ydl:
    ydl.download([video_url])
  print("Видео скачано в облако как match.mp4")


def analyze_video(video_path="match.mp4"):
  model = YOLO("yolov8n.pt")
  cap = cv2.VideoCapture(video_path)
  fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
  width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
  height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

  raw_data = []
  frame_idx = 0
  print("Запущен нейросетевой анализ видео...")

  while cap.isOpened():
    ret, frame = cap.read()
    if not ret:
      break
    frame_idx += 1
    if frame_idx % 5 != 0:
      continue

    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    green_mask = cv2.inRange(
        hsv, np.array([35, 40, 40]), np.array([85, 255, 255])
    )
    if np.mean(green_mask > 0) < 0.25:
      continue

    results = model.track(frame, persist=True, classes=[0, 32], verbose=False)
    if results[0].boxes.id is not None:
      boxes = results[0].boxes.xyxy.cpu().numpy()
      ids = results[0].boxes.id.int().cpu().tolist()
      clss = results[0].boxes.cls.int().cpu().tolist()

      for box, tid, cls in zip(boxes, ids, clss):
        x1, y1, x2, y2 = map(int, box)
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        fx = round((cx / width) * 105.0, 2)
        fy = round((cy / height) * 68.0, 2)

        if cls == 32:
          raw_data.append(
              [round(frame_idx / fps, 2), frame_idx, "ball", "Ball", 0, fx, fy, 0, 0, 0]
          )
        else:
          ty1, ty2 = y1 + int((y2 - y1) * 0.2), y1 + int((y2 - y1) * 0.5)
          tx1, tx2 = x1 + int((x2 - x1) * 0.25), x2 - int((x2 - x1) * 0.25)
          crop = frame[max(0, ty1) : max(1, ty2), max(0, tx1) : max(1, tx2)]
          b, g, r = np.mean(crop, axis=(0, 1)) if crop.size > 0 else (0, 0, 0)
          raw_data.append(
              [round(frame_idx / fps, 2), frame_idx, "player", "Unknown", tid, fx, fy, r, g, b]
          )

  cap.release()
  df = pd.DataFrame(
      raw_data,
      columns=["time_sec", "frame", "object_type", "team", "track_id", "field_x", "field_y", "r", "g", "b"],
  )

  players_mask = df["object_type"] == "player"
  if players_mask.sum() > 20:
    kmeans = KMeans(n_clusters=2, random_state=42, n_init=10)
    labels = kmeans.fit_predict(df.loc[players_mask, ["r", "g", "b"]])
    df.loc[players_mask, "team"] = [
        "Team_A" if l == 0 else "Team_B" for l in labels
    ]

  df["position"] = "N/A"
  for team_name in ["Team_A", "Team_B"]:
    t_df = df[(df["team"] == team_name) & (df["object_type"] == "player")]
    stats = (
        t_df.groupby("track_id")[["field_x", "field_y"]].median().reset_index()
    )
    top_ids = t_df["track_id"].value_counts().head(11).index
    stats = stats[stats["track_id"].isin(top_ids)].sort_values("field_x")

    pos_map = {}
    for idx, row in enumerate(stats.itertuples()):
      if idx == 0:
        role = "GK"
      elif idx <= 4:
        role = "LB" if row.field_y < 22 else ("RB" if row.field_y > 46 else "CB")
      elif idx <= 8:
        role = "LM" if row.field_y < 22 else ("RM" if row.field_y > 46 else "CM")
      else:
        role = "LW" if row.field_y < 22 else ("RW" if row.field_y > 46 else "ST")
      pos_map[row.track_id] = role

    df.loc[(df["team"] == team_name), "position"] = (
        df.loc[(df["team"] == team_name), "track_id"]
        .map(pos_map)
        .fillna("SUB")
    )

  df["event"] = ""
  ball_df = df[df["object_type"] == "ball"].copy()
  if len(ball_df) > 2:
    dist = np.hypot(ball_df["field_x"].diff(), ball_df["field_y"].diff())
    shots_idx = ball_df[dist > 8.0].index
    df.loc[shots_idx, "event"] = "kick_or_shot"

  out_cols = ["time_sec", "frame", "object_type", "team", "track_id", "position", "field_x", "field_y", "event"]
  df[out_cols].to_csv("match_tracking.csv", index=False, sep=";")

  summary = (
      df[df["object_type"] == "player"]
      .groupby(["team", "position"])
      .agg(avg_x=("field_x", "mean"), avg_y=("field_y", "mean"), samples=("frame", "count"))
      .round(2)
      .reset_index()
  )
  summary.to_csv("positions_summary.csv", index=False, sep=";")
  summary.to_excel("positions_summary.xlsx", index=False)
  print("Готово! Файлы match_tracking.csv, positions_summary.csv и positions_summary.xlsx созданы.")
