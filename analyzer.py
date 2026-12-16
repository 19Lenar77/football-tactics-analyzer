from datetime import datetime, timedelta, timezone
import re
from urllib.parse import urljoin
from bs4 import BeautifulSoup
import cv2
from ddgs import DDGS
import numpy as np
import pandas as pd
import requests
from sklearn.cluster import KMeans
from ultralytics import YOLO
import yt_dlp


def _parse_date_text(value):
  if not value:
    return None

  value = str(value).strip()
  patterns = (
      (r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", "%Y-%m-%d"),
      (r"\b(\d{4})/(\d{1,2})/(\d{1,2})\b", "%Y/%m/%d"),
      (r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", "%d.%m.%Y"),
  )
  for pattern, date_format in patterns:
    match = re.search(pattern, value)
    if match:
      date_value = match.group(0)
      if date_format == "%d.%m.%Y":
        date_value = date_value.replace("/", ".")
      try:
        return datetime.strptime(date_value, date_format).date()
      except ValueError:
        pass

  month_names = (
      "Jan|January|Feb|February|Mar|March|Apr|April|May|Jun|June|"
      "Jul|July|Aug|August|Sep|Sept|September|Oct|October|Nov|"
      "November|Dec|December"
  )
  english_patterns = (
      rf"\b(\d{{1,2}})\s+({month_names})\s+(\d{{4}})\b",
      rf"\b({month_names})\s+(\d{{1,2}})(?:st|nd|rd|th)?[,]?\s+(\d{{4}})\b",
  )
  for pattern in english_patterns:
    match = re.search(pattern, value, re.IGNORECASE)
    if match:
      try:
        if match.group(1).isdigit():
          return datetime.strptime(
              f"{match.group(1)} {match.group(2)} {match.group(3)}",
              "%d %b %Y",
          ).date()
        return datetime.strptime(
            f"{match.group(2)} {match.group(1)} {match.group(3)}",
            "%d %b %Y",
        ).date()
      except ValueError:
        pass
  return None


def _date_from_timestamp(value):
  try:
    return datetime.fromtimestamp(int(value), timezone.utc).date()
  except (TypeError, ValueError, OverflowError, OSError):
    return None


def _date_from_upload_value(value):
  if not value:
    return None
  value = str(value).strip()
  if re.fullmatch(r"\d{8}", value):
    try:
      return datetime.strptime(value, "%Y%m%d").date()
    except ValueError:
      return None
  if re.fullmatch(r"\d{10}", value):
    return _date_from_timestamp(value)
  return _parse_date_text(value)


def extract_match_from_input(user_input):
  """Извлекает дату и две команды из URL страницы статистики или скопированной строки."""
  raw_input = user_input.strip()
  raw_text = raw_input
  target_date = None

  if raw_text.startswith("http://") or raw_text.startswith("https://"):
    url_match = re.match(r"https?://\S+", raw_text)
    page_url = url_match.group(0) if url_match else raw_text
    print(f"Читаем данные матча со страницы: {page_url}")
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        )
    }
    resp = requests.get(page_url, headers=headers, timeout=15)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")

    og_title = soup.find("meta", property="og:title")
    og_text = (
        og_title["content"] if og_title and og_title.get("content") else ""
    )
    title_text = soup.title.get_text(" ", strip=True) if soup.title else ""
    raw_text = " | ".join(value for value in (og_text, title_text) if value)

    page_source = resp.text
    json_ld = " ".join(
        script.get_text(" ", strip=True)
        for script in soup.find_all("script", type="application/ld+json")
    )
    start_date = re.search(
        r'"startDate"\s*:\s*"(\d{4}-\d{2}-\d{2})', json_ld
    )
    if start_date:
      target_date = _parse_date_text(start_date.group(1))

    if target_date is None:
      start_timestamp = re.search(
          r'"startTimestamp"\s*:\s*(\d{10})', page_source
      )
      if start_timestamp:
        target_date = _date_from_timestamp(start_timestamp.group(1))

    if target_date is None:
      metadata_values = []
      for tag in soup.find_all("meta"):
        if tag.get("content"):
          metadata_values.append(tag["content"])
      for tag in soup.find_all("time"):
        metadata_values.extend(
            value for value in (tag.get("datetime"), tag.get_text(" ", strip=True))
            if value
        )
      for value in metadata_values:
        target_date = _parse_date_text(value)
        if target_date:
          break

    if target_date is None:
      target_date = _parse_date_text(raw_text)

    if target_date is None:
      url_suffix = raw_input[len(page_url):].strip()
      target_date = _parse_date_text(url_suffix)

  if target_date is None:
    target_date = _parse_date_text(raw_text)

  if target_date is None:
    raise ValueError(
        "Не удалось определить точную дату матча. Укажите дату вручную рядом"
        " со ссылкой, например: https://... 04.10.2026."
    )

  date_str = target_date.strftime("%Y-%m-%d")

  text_no_date = re.sub(
      r"\b(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[./]\d{1,2}[./]\d{4})\b",
      "",
      raw_text,
  )
  month_names = (
      "Jan|January|Feb|February|Mar|March|Apr|April|May|Jun|June|"
      "Jul|July|Aug|August|Sep|Sept|September|Oct|October|Nov|"
      "November|Dec|December"
  )
  text_no_date = re.sub(
      rf"\b(?:\d{{1,2}}\s+(?:{month_names})\s+\d{{4}}|"
      rf"(?:{month_names})\s+\d{{1,2}}(?:st|nd|rd|th)?[,]?\s+\d{{4}})\b",
      "",
      text_no_date,
      flags=re.IGNORECASE,
  )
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

  print(
      f"Распознано: '{team1}' против '{team2}' | "
      f"Точная дата матча: {date_str}"
  )
  return team1, team2, date_str


def is_matching_date(title, url, upload_date_str, target_dt):
  """Проверяет дату матча в тексте и допустимую дату публикации."""
  upload_date = _date_from_upload_value(upload_date_str)
  if upload_date and not (
      (target_dt - timedelta(days=1)).date()
      <= upload_date
      <= (target_dt + timedelta(days=10)).date()
  ):
    return False

  for value in (title or "", url or ""):
    date_patterns = (
        r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b",
        r"\b\d{1,2}[./]\d{1,2}[./]\d{4}\b",
        r"\b\d{1,2}\s+(?:Jan|January|Feb|February|Mar|March|Apr|April|May|"
        r"Jun|June|Jul|July|Aug|August|Sep|Sept|September|Oct|October|"
        r"Nov|November|Dec|December)\s+\d{4}\b",
        r"\b(?:Jan|January|Feb|February|Mar|March|Apr|April|May|Jun|June|"
        r"Jul|July|Aug|August|Sep|Sept|September|Oct|October|Nov|November|"
        r"Dec|December)\s+\d{1,2}(?:st|nd|rd|th)?[,]?\s+\d{4}\b",
    )
    for pattern in date_patterns:
      for match in re.finditer(pattern, str(value), re.IGNORECASE):
        explicit_date = _parse_date_text(match.group(0))
        if explicit_date and explicit_date != target_dt.date():
          return False
    years = re.findall(r"\b(?:19|20)\d{2}\b", str(value))
    if any(int(year) != target_dt.year for year in years):
      return False
  return True


def search_matches(user_input):
  t1, t2, date_str = extract_match_from_input(user_input)
  target_dt = datetime.strptime(date_str, "%Y-%m-%d")
  year = target_dt.strftime("%Y")
  date_variants = (
      target_dt.strftime("%Y-%m-%d"),
      target_dt.strftime("%d.%m.%Y"),
      target_dt.strftime("%d/%m/%Y"),
      target_dt.strftime("%d %b %Y"),
      target_dt.strftime("%b %d %Y"),
      target_dt.strftime("%b %-d %Y"),
  )
  date_str, date_ru, _, date_en, _, _ = date_variants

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
  print(
      f"Поиск записей матча {t1} — {t2} строго за {date_str} "
      f"(окно публикации до 10 дней)..."
  )

  # 1. Rutube API: date-specific and year-specific queries.
  rutube_queries = (
      f"{t1_short} {t2_short} {date_ru}",
      f"{t1_short} {t2_short} {year}",
  )
  for query in rutube_queries:
    try:
      response = requests.get(
          "https://rutube.ru/api/search/video/",
          params={"query": query, "format": "json"},
          timeout=15,
      )
      response.raise_for_status()
      payload = response.json()
      entries = payload.get("results", []) if isinstance(payload, dict) else []
      for entry in entries:
        title = entry.get("title", "")
        try:
          duration = float(entry.get("duration") or 0)
        except (TypeError, ValueError):
          duration = 0
        created_ts = entry.get("created_ts")
        created_date = _date_from_timestamp(created_ts)
        upload_date = (
            created_date.strftime("%Y%m%d")
            if created_date
            else created_ts
        )
        video_url = entry.get("video_url") or entry.get("url")
        if not video_url and entry.get("id"):
          video_url = f"https://rutube.ru/video/{entry['id']}/"
        if (
            video_url
            and duration >= 2100
            and is_matching_date(title, video_url, upload_date, target_dt)
        ):
          found.append({
              "source": "Rutube",
              "title": title,
              "info": f"{round(duration / 60)} мин",
              "url": video_url,
          })
    except Exception as e:
      print(f"Примечание по Rutube API ({query}): {e}")

  # 2. Search football archives and verify the post date/title.
  archive_queries = (
      (
          "https://fullmatchsports.cc/",
          {"s": f"{t1_short} {t2_short} {year} {date_ru}"},
      ),
      (
          "https://soccercatch.com/",
          {"query": f"{t1_short} {t2_short} {year} {date_ru}"},
      ),
  )
  for archive_url, params in archive_queries:
    try:
      response = requests.get(
          archive_url,
          params=params,
          headers={"User-Agent": "Mozilla/5.0"},
          timeout=15,
      )
      response.raise_for_status()
      soup = BeautifulSoup(response.text, "html.parser")
      for anchor in soup.find_all("a", href=True):
        href = urljoin(response.url, anchor["href"])
        post = anchor.find_parent(["article", "li"])
        if post is None:
          post = anchor.parent
        heading = post.find(re.compile(r"^h[1-6]$")) if post else None
        title = (
            heading.get_text(" ", strip=True)
            if heading
            else anchor.get_text(" ", strip=True)
        )
        time_tag = post.find("time") if post else None
        upload_date = ""
        if time_tag:
          upload_date = time_tag.get("datetime") or time_tag.get_text(
              " ", strip=True
          )
        if not upload_date:
          archive_path_date = re.search(
              r"/(20\d{2})/(\d{1,2})/(\d{1,2})(?:/|$)", href
          )
          if archive_path_date:
            upload_date = "".join(archive_path_date.groups())
        searchable_text = f"{title} {href}".lower()
        if (
            title
            and any(
                domain in href
                for domain in ("fullmatchsports.cc", "soccercatch.com")
            )
            and not any(word in searchable_text for word in bad_words)
            and is_matching_date(title, href, upload_date, target_dt)
        ):
          found.append({
              "source": "Football archive",
              "title": title,
              "info": "Архив / Видеопост",
              "url": href,
          })
    except Exception as e:
      print(f"Примечание по футбольному архиву ({archive_url}): {e}")

  # 3. Focused web searches on known video hosts and archives.
  platforms = (
      "vk.com",
      "vkvideo.ru",
      "ok.ru",
      "rutube.ru",
      "dailymotion.com",
      "fullmatchsports.cc",
      "soccercatch.com",
      "footyfull.com",
      "footballia.net",
  )
  web_queries = (
      f"{t1_short} {t2_short} {date_en} full match",
      f"{t1_short} {t2_short} {date_ru} полный матч",
      f"{t1_short} {t2_short} {date_str} replay",
  )
  try:
    with DDGS() as ddgs:
      for query in web_queries:
        try:
          for result in ddgs.text(query, max_results=10):
            title = result.get("title", "")
            url = result.get("href", "")
            upload_date = result.get("published") or result.get("date")
            if (
                url
                and any(domain in url.lower() for domain in platforms)
                and not any(word in f"{title} {url}".lower() for word in bad_words)
                and is_matching_date(title, url, upload_date, target_dt)
            ):
              found.append({
                  "source": "Web/Archive",
                  "title": title,
                  "info": "Архив / Видеохостинг",
                  "url": url,
              })
        except Exception as e:
          print(f"Примечание по веб-поиску ({query}): {e}")
  except Exception as e:
    print(f"Примечание по веб-поиску: {e}")

  # 4. YouTube search: duration, stop-word, and date-window checks.
  ydl_opts = {
      "quiet": True,
      "extract_flat": False,
      "ignoreerrors": True,
      "noplaylist": True,
  }
  yt_queries = (
      f"ytsearch10:{t1_short} {t2_short} {date_en} full match",
      f"ytsearch10:{t1} vs {t2} {date_str}",
  )
  with yt_dlp.YoutubeDL(ydl_opts) as ydl:
    for query in yt_queries:
      try:
        info = ydl.extract_info(query, download=False)
        for entry in (info or {}).get("entries", []):
          if not entry:
            continue
          title = entry.get("title", "")
          dur = entry.get("duration", 0)
          url = entry.get("webpage_url")
          if any(w in title.lower() for w in bad_words):
            continue
          if (
              dur
              and dur >= 2100
              and url
              and is_matching_date(
                  title, url, entry.get("upload_date"), target_dt
              )
          ):
            found.append({
                "source": "YouTube",
                "title": title,
                "info": f"{round(dur / 60)} мин",
                "url": url,
            })
      except Exception as e:
        print(f"Примечание по YouTube ({query}): {e}")

  unique = list({video["url"]: video for video in found}.values())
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
  aggregator_domains = (
      "fullmatchsports.cc",
      "soccercatch.com",
      "footyfull.com",
  )
  if any(domain in video_url.lower() for domain in aggregator_domains):
    response = requests.get(
        video_url,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=20,
    )
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    embedded_urls = []
    for tag in soup.find_all(["iframe", "a"], src=True):
      embedded_urls.append(urljoin(response.url, tag["src"]))
    for tag in soup.find_all("a", href=True):
      embedded_urls.append(urljoin(response.url, tag["href"]))
    embedded_urls.extend(
        urljoin(response.url, match.group(0).replace(r"\/", "/"))
        for match in re.finditer(
            r"""https?:\\?/\\?/[^"'\s<>]+|(?:https?:)?//[^"'\s<>]+"""
            r"""|[^"'\s<>]+(?:\.m3u8|\.mp4)(?:\?[^"'\s<>]*)?""",
            response.text,
            re.IGNORECASE,
        )
    )
    video_hosts = (
        "youtube.com",
        "youtu.be",
        "ok.ru",
        "dailymotion.com",
        "vk.com",
        "vkvideo.ru",
        "rutube.ru",
        ".m3u8",
        ".mp4",
    )
    candidates = list(dict.fromkeys(
        url for url in embedded_urls
        if any(host in url.lower() for host in video_hosts)
    ))
    candidates.append(video_url)
    failures = []
    for candidate in candidates:
      try:
        with yt_dlp.YoutubeDL(ydl_down) as ydl:
          download_status = ydl.download([candidate])
        if download_status:
          raise RuntimeError(f"yt-dlp завершился с кодом {download_status}")
        print("Видео скачано в облако как match.mp4")
        return
      except Exception as e:
        failures.append(f"{candidate}: {e}")
    raise RuntimeError(
        "Не удалось скачать встроенное видео агрегатора. "
        + "; ".join(failures)
    )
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
