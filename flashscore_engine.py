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

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}

def safe_get_text(url):
  if HAS_CFFI:
    r = cffi_requests.get(url, headers=HEADERS, impersonate="chrome124", timeout=10)
    r.raise_for_status()
    return r.text
  r = requests.get(url, headers=HEADERS, timeout=10)
  r.raise_for_status()
  return r.text

def parse_flashscore_url(url):
  """Извлекает названия команд из URL Flashscore и дату со страницы."""
  url = url.strip()
  slugs = re.findall(r"([a-z0-9-]+)-[A-Za-z0-9]{8}/", url)
  if len(slugs) < 2:
    raise ValueError(f"Не удалось распознать названия команд из ссылки:\n{url}")

  t1 = slugs[0].replace("-", " ").title()
  t2 = slugs[1].replace("-", " ").title()

  date_str = None
  try:
    html = safe_get_text(url)
    m_iso = re.search(r'"startDate"\s*:\s*"(\d{4}-\d{2}-\d{2})', html)
    if m_iso:
      date_str = datetime.strptime(m_iso.group(1), "%Y-%m-%d").strftime("%d.%m.%Y")
    else:
      m_ts = re.search(r'"startTimestamp"\s*:\s*(\d{10})', html)
      if m_ts:
        date_str = datetime.fromtimestamp(int(m_ts.group(1))).strftime("%d.%m.%Y")
      else:
        m_d = re.search(r"\b(\d{2}\.\d{2}\.\d{4})\b", html)
        if m_d:
          date_str = m_d.group(1)
  except Exception:
    pass

  if not date_str:
    date_str = datetime.now().strftime("%d.%m.%Y")

  return t1, t2, date_str

def build_match_signature(df):
  """Строит матрицу тепловых карт 6x4 по 10 позициям и вектор игровой статистики."""
  positions = ["GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST"]
  p_df = df[df["object_type"] == "player"] if "object_type" in df.columns else df

  heatmaps = {}
  for pos in positions:
    sub = p_df[p_df["position"] == pos] if "position" in p_df.columns else p_df
    if len(sub) > 0:
      h, _, _ = np.histogram2d(sub["field_x"], sub["field_y"], bins=[6, 4], range=[[0, 105], [0, 68]])
      norm = np.linalg.norm(h)
      heatmaps[pos] = h / norm if norm > 0 else h
    else:
      heatmaps[pos] = np.zeros((6, 4))

  avg_x = float(p_df["field_x"].mean()) if len(p_df) else 52.5
  left_pct = float((p_df["field_y"] < 22.6).mean()) * 100 if len(p_df) else 33.3
  right_pct = float((p_df["field_y"] > 45.3).mean()) * 100 if len(p_df) else 33.3
  shots_cnt = int(df["event"].astype(str).str.contains("shot|kick", case=False).sum()) if "event" in df.columns else 0
  poss = float(df["possession"].iloc[0]) if "possession" in df.columns and len(df) else 50.0
  passes = float(df["passes"].iloc[0]) if "passes" in df.columns and len(df) else 350.0

  stats_vec = np.array([
      avg_x / 105.0,
      left_pct / 100.0,
      right_pct / 100.0,
      min(shots_cnt / 25.0, 1.0),
      poss / 100.0,
      min(passes / 700.0, 1.0),
  ])
  raw_info = {
      "poss": round(poss, 0),
      "shots": shots_cnt,
      "passes": round(passes, 0),
      "avg_x": round(avg_x, 1),
  }
  return {"heatmaps": heatmaps, "stats_vec": stats_vec, "raw_info": raw_info}

def _pairwise_base_score(sig1, sig2):
  """Контрастная оценка схожести двух матчей по картам и статистике."""
  positions = ["GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST"]
  hm_scores = []
  for pos in positions:
    m1, m2 = sig1["heatmaps"][pos], sig2["heatmaps"][pos]
    s1, s2 = float(np.sum(m1)), float(np.sum(m2))
    if s1 > 0 and s2 > 0:
      p1, p2 = m1 / s1, m2 / s2
      overlap = float(np.sum(np.minimum(p1, p2)))
      hm_scores.append((overlap ** 1.35) * 100.0)
  hm_sim = float(np.mean(hm_scores)) if hm_scores else 0.0

  v1, v2 = sig1["stats_vec"], sig2["stats_vec"]
  weights = np.array([0.25, 0.15, 0.15, 0.20, 0.15, 0.10])
  abs_diff = np.abs(v1 - v2)
  weighted_err = float(np.sum(weights * np.minimum(abs_diff * 2.2, 1.0)))
  stat_sim = max(0.0, (1.0 - weighted_err) * 100.0)
  return hm_sim, stat_sim

def analyze_series_dynamics(matches_list):
  """Считает индивидуальную стабильность каждого из 3 матчей, тренд изменения (Δ%) и дни отдыха."""
  valid = [m for m in matches_list if m.get("sig") is not None]
  if not valid:
    return 100.0

  # Сортируем копию по дате от старого к новому для расчёта отдыха и тренда
  def parse_d(d_str):
    try:
      return datetime.strptime(str(d_str).strip(), "%d.%m.%Y")
    except Exception:
      return datetime.min

  chron = sorted(valid, key=lambda x: parse_d(x.get("date", "")))
  n = len(chron)

  for idx, m in enumerate(chron):
    # 1. Индивидуальная стабильность конкретного матча (насколько он близок к остальным играм команды)
    if n < 2:
      base_stab = 100.0
    else:
      others = [chron[j]["sig"] for j in range(n) if j != idx]
      scores = []
      for o_sig in others:
        hm_s, st_s = _pairwise_base_score(m["sig"], o_sig)
        scores.append(0.6 * hm_s + 0.4 * st_s)
      base_stab = float(np.mean(scores))

    # 2. Интервал отдыха между матчами (учёт усталости / плотного графика)
    rest_days = None
    if idx > 0:
      d_curr = parse_d(m.get("date", ""))
      d_prev = parse_d(chron[idx - 1].get("date", ""))
      if d_curr != datetime.min and d_prev != datetime.min:
        rest_days = max((d_curr - d_prev).days, 1)
        if rest_days <= 3:
          base_stab = max(0.0, base_stab - 4.5)  # поправка на усталость при игре через 2-3 дня

    m["match_stability"] = round(base_stab, 1)
    m["rest_days"] = rest_days

    # 3. Вектор изменения (тренд Δ%) относительно предыдущей игры
    if idx == 0:
      m["trend_delta"] = 0.0
    else:
      m["trend_delta"] = round(m["match_stability"] - chron[idx - 1]["match_stability"], 1)

  avg_stab = round(float(np.mean([m["match_stability"] for m in chron])), 1)
  return avg_stab

def compute_series_stability(sigs_list):
  """Совместимость со старым вызовом."""
  wrapped = [{"sig": s} for s in sigs_list if s is not None]
  return analyze_series_dynamics(wrapped)

def compute_similarity_details(sig_base, sig_cand, stab_base=100.0, stab_cand=100.0, trend_base=0.0, trend_cand=0.0):
  """Возвращает (итоговый %, % карт, % статистики) с синхронным учётом динамики (тренда)."""
  hm_sim, stat_sim = _pairwise_base_score(sig_base, sig_cand)

  # Сравниваем уровень стабильности в этом матче + синхронность направления сдвига (тренда)
  stab_diff = abs(float(stab_base) - float(stab_cand))
  trend_diff = abs(float(trend_base) - float(trend_cand))
  dyn_sim = max(0.0, 100.0 - (stab_diff * 1.2 + trend_diff * 1.4))

  total = 0.45 * hm_sim + 0.30 * stat_sim + 0.25 * dyn_sim
  return (
      min(max(round(total, 1), 0.0), 100.0),
      min(max(round(hm_sim, 1), 0.0), 100.0),
      min(max(round(stat_sim, 1), 0.0), 100.0),
  )

def compute_similarity(sig_base, sig_cand, stab_base=100.0, stab_cand=100.0):
  return compute_similarity_details(sig_base, sig_cand, stab_base, stab_cand)[0]
