from datetime import datetime
import os
import re

import certifi
import numpy as np
import pandas as pd
import requests

os.environ["SSL_CERT_FILE"] = certifi.where()


def parse_flashscore_url(url):
  """Return both team names and the match date parsed from a Flashscore page."""
  url = url.strip()
  slugs = re.findall(r"([a-z0-9-]+)-[A-Za-z0-9]{8}/", url)
  if len(slugs) < 2:
    raise ValueError(f"Не удалось распознать названия команд из ссылки:\n{url}")

  teams = [slug.replace("-", " ").title() for slug in slugs[:2]]
  match_date = datetime.now().strftime("%d.%m.%Y")
  try:
    response = requests.get(url, timeout=15, verify=certifi.where())
    response.raise_for_status()
    page = response.text

    timestamp = re.search(r'"startTimestamp"\s*:\s*(\d{10})', page)
    if timestamp:
      match_date = datetime.fromtimestamp(int(timestamp.group(1))).strftime(
          "%d.%m.%Y"
      )
    else:
      date_match = re.search(
          r'(?<!\d)(\d{4}-\d{2}-\d{2}|\d{2}[./]\d{2}[./]\d{4})(?!\d)',
          page,
      )
      if date_match:
        raw_date = date_match.group(1)
        for date_format in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
          try:
            match_date = datetime.strptime(raw_date, date_format).strftime(
                "%d.%m.%Y"
            )
            break
          except ValueError:
            continue
  except requests.RequestException:
    pass

  return teams[0], teams[1], match_date


def build_match_signature(df):
  positions = ["GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST"]
  heatmaps = {}
  for pos in positions:
    sub = df[df["position"] == pos]
    if len(sub) > 0:
      heatmap, _, _ = np.histogram2d(
          sub["field_x"],
          sub["field_y"],
          bins=[6, 4],
          range=[[0, 105], [0, 68]],
      )
      norm = np.linalg.norm(heatmap)
      heatmaps[pos] = heatmap / norm if norm > 0 else heatmap
    else:
      heatmaps[pos] = np.zeros((6, 4))

  avg_x = float(df["field_x"].mean()) if len(df) else 52.5
  left_pct = float((df["field_y"] < 22.6).mean()) * 100 if len(df) else 33.3
  right_pct = float((df["field_y"] > 45.3).mean()) * 100 if len(df) else 33.3
  shots = int((df["event"] == "shot").sum()) if "event" in df else 0
  stats_vec = np.array([
      avg_x / 105.0,
      left_pct / 100.0,
      right_pct / 100.0,
      min(shots / 25.0, 1.0),
  ])
  return {"heatmaps": heatmaps, "stats_vec": stats_vec}


def compute_similarity(sig_base, sig_cand):
  positions = ["GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST"]
  hm_scores = []
  for pos in positions:
    hm_base = sig_base["heatmaps"][pos]
    hm_cand = sig_cand["heatmaps"][pos]
    if np.any(hm_base) and np.any(hm_cand):
      hm_scores.append(float(np.sum(hm_base * hm_cand)))
  hm_sim = np.mean(hm_scores) * 100 if hm_scores else 0.0

  stats_base = sig_base["stats_vec"]
  stats_cand = sig_cand["stats_vec"]
  norm_base, norm_cand = np.linalg.norm(stats_base), np.linalg.norm(stats_cand)
  stat_sim = (
      float(np.dot(stats_base, stats_cand) / (norm_base * norm_cand)) * 100
      if norm_base > 0 and norm_cand > 0
      else 0.0
  )
  return min(max(round(0.6 * hm_sim + 0.4 * stat_sim, 1), 0.0), 100.0)
