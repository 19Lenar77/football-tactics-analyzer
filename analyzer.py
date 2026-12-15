from datetime import datetime
import cv2
from duckduckgo_search import DDGS
import numpy as np
import pandas as pd
from sklearn.cluster import KMeans
from ultralytics import YOLO
import yt_dlp

def search_matches(t1, t2, date_str):
  dt = datetime.strptime(date_str, "%Y-%m-%d")
  year = dt.strftime("%Y")
  date_ru = dt.strftime("%d.%m.%Y")
  results_list = []

  queries = [
      f"vksearch10:{t1} {t2} {year} полный матч",
      f"vksearch10:{t1} {t2} {date_ru}",
      f"ytsearch10:{t1} vs {t2} {year} full match",
  ]

  ydl_opts = {
      "quiet": True,
      "extract_flat": False,
      "ignoreerrors": True,
      "noplaylist": True,
  }
  print(f"Анонимный поиск: {t1} — {t2} ({date_str})...")

  with yt_dlp.YoutubeDL(ydl_opts) as ydl:
    for q in queries:
      try:
        info = ydl.extract_info(q, download=False)
        for entry in info.get("entries", []):
          if not entry:
            continue
          dur = entry.get("duration", 0)
          if dur and dur >= 2700:
            results_list.append({
                "source": entry.get("extractor_key", "Host"),
                "title": entry.get("title", ""),
                "min": round(dur / 60),
                "url": entry.get("webpage_url"),
            })
      except Exception:
        continue

  web_query = (
      f'"{t1}" "{t2}" "{year}" ("full match" OR "полный матч")'
      " (site:fullmatchsports.cc OR site:ok.ru OR site:dailymotion.com)"
  )
  with DDGS() as ddgs:
    for r in ddgs.text(web_query, max_results=8):
      results_list.append({
          "source": "OpenArchive",
          "title": r.get("title"),
          "min": "Архив",
          "url": r.get("href"),
      })

  unique = {v["url"]: v for v in results_list}.values()
  for i, v in enumerate(unique, 1):
    print(f"{i}. [{v['source']}] {v['title']} ({v['min']} мин)")
    print(f"   URL: {v['url']}")

def download_video(video_url):
  ydl_down = {
      "format": "bestvideo[height<=720][ext=mp4]/best[height<=720]",
      "outtmpl": "match.mp4",
      "overwrites": True,
  }
  with yt_dlp.YoutubeDL(ydl_down) as ydl:
    ydl.download([video_url])
  print("Видео сохранено в облаке как match.mp4")

def analyze_video(video_path="match.mp4"):
  model = YOLO("yolov8n.pt")
  cap = cv2.VideoCapture(video_path)
  fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
  width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
  height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

  raw_data = []
  frame_idx = 0
  print("Запущен трекинг игроков и мяча...")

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
  summary.to_excel("positions_summary.xls", index=False, engine="xlwt")
  print("Готово! Сохранены match_tracking.csv, positions_summary.csv и positions_summary.xls")
