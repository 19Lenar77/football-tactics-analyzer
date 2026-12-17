from datetime import datetime
import os
import re
import certifi
import numpy as np
import pandas as pd
import requests

os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()

try:
  from curl_cffi import requests as cffi_requests

  HAS_CFFI = True
except ImportError:
  HAS_CFFI = False

POS_MAP = {
    "Goalkeeper": "GK",
    "G": "GK",
    "Left Back": "LB",
    "Left Wing Back": "LB",
    "DL": "LB",
    "Right Back": "RB",
    "Right Wing Back": "RB",
    "DR": "RB",
    "Center Back": "CB",
    "Left Center Back": "CB",
    "Right Center Back": "CB",
    "DC": "CB",
    "Left Midfield": "LM",
    "Left Defensive Midfield": "LM",
    "ML": "LM",
    "Right Midfield": "RM",
    "Right Defensive Midfield": "RM",
    "MR": "RM",
    "Center Defensive Midfield": "CM",
    "Center Midfield": "CM",
    "Left Center Midfield": "CM",
    "Right Center Midfield": "CM",
    "Center Attacking Midfield": "CM",
    "MC": "CM",
    "DM": "CM",
    "AM": "CM",
    "Left Wing": "LW",
    "Left Attacking Midfield": "LW",
    "AML": "LW",
    "Right Wing": "RW",
    "Right Attacking Midfield": "RW",
    "AMR": "RW",
    "Center Forward": "ST",
    "Left Center Forward": "ST",
    "Right Center Forward": "ST",
    "Secondary Striker": "ST",
    "FW": "ST",
    "ST": "ST",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        " (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}


def safe_get_text(url):
  if HAS_CFFI:
    r = cffi_requests.get(url, impersonate="chrome124", timeout=15)
    r.raise_for_status()
    return r.text
  r = requests.get(url, headers=HEADERS, timeout=15)
  r.raise_for_status()
  return r.text


def safe_get_json(url):
  h = dict(HEADERS)
  h["Referer"] = "https://sofascore.com"
  h["Origin"] = "https://sofascore.com"
  if HAS_CFFI:
    r = cffi_requests.get(url, headers=h, impersonate="chrome124", timeout=15)
    r.raise_for_status()
    return r.json()
  r = requests.get(url, headers=h, timeout=15)
  r.raise_for_status()
  return r.json()


def parse_flashscore_url(url):
  """Извлекает команды и дату матча из ссылки Flashscore."""
  url = url.strip()
  html = safe_get_text(url)

  date_str = None
  m_iso = re.search(r'"startDate"\s*:\s*"(\d{4}-\d{2}-\d{2})', html)
  if m_iso:
    date_str = datetime.strptime(m_iso.group(1), "%Y-%m-%d").strftime(
        "%d.%m.%Y"
    )
  else:
    m_ts = re.search(r'"startTimestamp"\s*:\s*(\d{10})', html)
    if m_ts:
      date_str = datetime.fromtimestamp(int(m_ts.group(1))).strftime("%d.%m.%Y")
    else:
      m_d = re.search(r"\b(\d{2}\.\d{2}\.\d{4})\b", html)
      if m_d:
        date_str = m_d.group(1)

  if not date_str:
    date_str = datetime.now().strftime("%d.%m.%Y")

  title_m = re.search(
      r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']',
      html,
      re.I,
  )
  if not title_m:
    title_m = re.search(r"<title[^>]*>([^<]+)</title>", html, re.I)

  raw_title = title_m.group(1) if title_m else ""
  clean_t = re.split(r"\||— Flashscore|Flashscore", raw_title)[0]
  clean_t = re.sub(r"\b\d+\s*:\s*\d+\b", "", clean_t).strip()

  parts = re.split(r"\s+(?:-|—|–|vs\.?)\s+", clean_t)
  if len(parts) >= 2:
    t1 = re.sub(r"[^\w\sа-яА-ЯёЁ-]", "", parts[0]).strip()
    t2 = re.sub(r"[^\w\sа-яА-ЯёЁ-]", "", parts[1]).strip()
  else:
    slugs = re.findall(r"/([a-z0-9-]+)-[a-zA-Z0-9]{8}/", url)
    if len(slugs) >= 2:
      t1 = slugs[0].replace("-", " ").title()
      t2 = slugs[1].replace("-", " ").title()
    else:
      raise ValueError(f"Не удалось определить команды по ссылке: {url}")

  return t1, t2, date_str


def fetch_tracking_for_match(target_team, opponent_team, date_ddmmyyyy):
  """Загружает координаты игроков (105x68 м) и события из открытого API Sofascore."""
  target_dt = datetime.strptime(date_ddmmyyyy, "%d.%m.%Y").date()
  q = f"{target_team} {opponent_team}"
  search_url = (
      f"https://sofascore.com{requests.utils.quote(q)}"
  )

  data = safe_get_json(search_url)
  event_id = None
  is_home = True

  for item in data.get("results", []):
    if item.get("type") != "event":
      continue
    ev = item.get("entity", {})
    ts = ev.get("startTimestamp")
    if not ts:
      continue
    ev_date = datetime.fromtimestamp(ts).date()
    if abs((ev_date - target_dt).days) <= 1:
      event_id = ev.get("id")
      home_name = ev.get("homeTeam", {}).get("name", "").lower()
      away_name = ev.get("awayTeam", {}).get("name", "").lower()
      t_low = target_team.lower().split()[0]
      is_home = (t_low in home_name) or (t_low not in away_name)
      break

  if not event_id:
    raise RuntimeError(
        f"Матч '{target_team} - {opponent_team}' ({date_ddmmyyyy}) не найден в"
        " базе координат."
    )

  pos_url = (
      f"https://sofascore.com{event_id}/average-positions"
  )
  pos_data = safe_get_json(pos_url)
  players_list = pos_data.get("home" if is_home else "away", [])

  rows = []
  for p_entry in players_list:
    p_info = p_entry.get("player", {})
    p_id = p_info.get("id")
    p_name = p_info.get("name", "")
    raw_pos = p_info.get("position", "MC")
    pos_short = POS_MAP.get(raw_pos, "CM")

    try:
      hm_url = f"https://sofascore.com{event_id}/player/{p_id}/heatmap"
      hm_data = safe_get_json(hm_url)
      points = hm_data.get("heatmap", [])
    except Exception:
      points = []

    if points:
      for idx, pt in enumerate(points):
        fx = round(float(pt.get("x", 50)) * 1.05, 2)
        fy = round(float(pt.get("y", 50)) * 0.68, 2)
        rows.append([idx, pos_short, fx, fy, "touch", p_name])
    else:
      avg_x = round(float(p_entry.get("averageX", 50)) * 1.05, 2)
      avg_y = round(float(p_entry.get("averageY", 50)) * 0.68, 2)
      for idx in range(10):
        rows.append([idx, pos_short, avg_x, avg_y, "avg", p_name])

  try:
    shot_url = f"https://sofascore.com{event_id}/shotmap"
    shot_data = safe_get_json(shot_url)
    for s in shot_data.get("shotmap", []):
      if s.get("isHome") == is_home:
        sc = s.get("playerCoordinates", {})
        fx = round(float(sc.get("x", 90)) * 1.05, 2)
        fy = round(float(sc.get("y", 34)) * 0.68, 2)
        rows.append([0, "ST", fx, fy, "shot", ""])
  except Exception:
    pass

  if not rows:
    raise RuntimeError(
        f"Для матча {target_team} ({date_ddmmyyyy}) нет координат игроков."
    )

  return pd.DataFrame(
      rows,
      columns=["time_sec", "position", "field_x", "field_y", "event", "player"],
  )


def build_match_signature(df):
  """Строит матрицу тепловых карт 6x4 по 10 позициям и вектор статистики."""
  positions = ["GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST"]
  heatmaps = {}
  for pos in positions:
    sub = df[df["position"] == pos]
    if len(sub) > 0:
      h, _, _ = np.histogram2d(
          sub["field_x"],
          sub["field_y"],
          bins=[6, 4],
          range=[[0, 105], [0, 68]],
      )
      norm = np.linalg.norm(h)
      heatmaps[pos] = h / norm if norm > 0 else h
    else:
      heatmaps[pos] = np.zeros((6, 4))

  avg_x = float(df["field_x"].mean()) if len(df) else 52.5
  left_pct = float((df["field_y"] < 22.6).mean()) * 100 if len(df) else 33.3
  right_pct = float((df["field_y"] > 45.3).mean()) * 100 if len(df) else 33.3
  shots_cnt = int((df["event"] == "shot").sum())

  stats_vec = np.array([
      avg_x / 105.0,
      left_pct / 100.0,
      right_pct / 100.0,
      min(shots_cnt / 25.0, 1.0),
  ])
  return {"heatmaps": heatmaps, "stats_vec": stats_vec}


def compute_similarity(sig_base, sig_cand):
  """Комбинированный процент схожести (60% тепловые карты + 40% статистика)."""
  positions = ["GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST"]
  hm_scores = []
  for pos in positions:
    m1, m2 = sig_base["heatmaps"][pos], sig_cand["heatmaps"][pos]
    if np.any(m1) and np.any(m2):
      hm_scores.append(float(np.sum(m1 * m2)))
  hm_sim = (np.mean(hm_scores) * 100) if hm_scores else 0.0

  v1, v2 = sig_base["stats_vec"], sig_cand["stats_vec"]
  n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
  stat_sim = (
      (float(np.dot(v1, v2) / (n1 * n2)) * 100) if (n1 > 0 and n2 > 0) else 0.0
  )

  return min(max(round(0.6 * hm_sim + 0.4 * stat_sim, 1), 0.0), 100.0)
