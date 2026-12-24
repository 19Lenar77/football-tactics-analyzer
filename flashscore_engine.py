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
    """Строит тепловые карты 6x4 по 10 позициям и вектор показателей по закономерностям Б.Г. Чирвы."""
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

    total_pts = len(p_df)
    avg_x = float(p_df["field_x"].mean()) if total_pts else 52.5

    # Показатели Б.Г. Чирвы по реальным координатам поля (105x68 м):
    # 1. Зона атаки (<= 35 м от ворот соперника, т.е. field_x >= 70.0) — 3x вероятность гола (табл. 6)
    att_zone_mask = (p_df["field_x"] >= 70.0) if total_pts else pd.Series(dtype=bool)
    att_zone_pct = float(att_zone_mask.mean()) * 100.0 if total_pts else 25.0

    # 2. Штрафная площадь (16.5 м от ворот: field_x >= 88.5, ширина 40.32 м: 13.84 <= field_y <= 54.16) — 85% голов (табл. 7)
    if total_pts:
        box_mask = (p_df["field_x"] >= 88.5) & (p_df["field_y"] >= 13.84) & (p_df["field_y"] <= 54.16)
        box_pct = float(box_mask.mean()) * 100.0
    else:
        box_pct = 8.0

    # 3. Фланговые коридоры подачи в зоне атаки (между боковой линией поля и линией штрафной, рис. 15)
    if total_pts and int(att_zone_mask.sum()) > 0:
        att_sub = p_df[att_zone_mask]
        flank_att_mask = (att_sub["field_y"] < 13.84) | (att_sub["field_y"] > 54.16)
        flank_att_pct = float(flank_att_mask.mean()) * 100.0
    else:
        flank_att_pct = 20.0

    shots_cnt = int(df["event"].astype(str).str.contains("shot|kick", case=False).sum()) if "event" in df.columns else 0
    poss = float(df["possession"].iloc[0]) if "possession" in df.columns and len(df) else 50.0
    passes = float(df["passes"].iloc[0]) if "passes" in df.columns and len(df) else 350.0

    # 4. Правило 1-5 передач (рис. 14, табл. 30): сколько передач уходит на 1 удар (меньше = вертикальнее и опаснее)
    passes_per_shot = round(passes / max(float(shots_cnt), 1.0), 1)
    # Индекс вертикальности (0..1): 15 пасов/удар -> ~1.0 (острые быстрые атаки), 80+ пасов/удар -> ~0.15 (стерильный контроль)
    verticality = float(np.clip(1.0 - (passes_per_shot - 15.0) / 75.0, 0.05, 1.0))

    stats_vec = np.array([
        avg_x / 105.0,                    # 0: средняя высота блока
        min(att_zone_pct / 55.0, 1.0),    # 1: давление в зоне атаки <= 35 м (Чирва, табл. 6)
        min(box_pct / 25.0, 1.0),         # 2: плотность в штрафной площади (Чирва, табл. 7, 31)
        min(shots_cnt / 22.0, 1.0),       # 3: интенсивность ударов
        verticality,                      # 4: вертикальность атак / правило 1-5 передач (Чирва, табл. 30)
        min(flank_att_pct / 50.0, 1.0),   # 5: доля фланговых коридоров в атаке (Чирва, рис. 15)
        poss / 100.0,                     # 6: владение мячом (сниженный вес по табл. 29)
    ])

    raw_info = {
        "poss": round(poss, 0),
        "shots": shots_cnt,
        "passes": round(passes, 0),
        "avg_x": round(avg_x, 1),
        "att_zone_pct": round(att_zone_pct, 1),
        "box_pct": round(box_pct, 1),
        "passes_per_shot": passes_per_shot,
        "flank_att_pct": round(flank_att_pct, 1),
    }
    return {"heatmaps": heatmaps, "stats_vec": stats_vec, "raw_info": raw_info}

def _pairwise_base_score(sig1, sig2):
    """Оценка схожести двух матчей с весами по информативности показателей Б.Г. Чирвы."""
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
    # Совместимость со старыми 6-элементными векторами, если загружен старый кэш
    if len(v1) == 7 and len(v2) == 7:
        # Веса по Чирве: [высота линии, зона атаки <=35м, штрафная, удары, вертикальность, фланги атаки, владение]
        weights = np.array([0.16, 0.22, 0.22, 0.14, 0.12, 0.08, 0.06])
    else:
        n_min = min(len(v1), len(v2))
        v1, v2 = v1[:n_min], v2[:n_min]
        weights = np.ones(n_min) / max(n_min, 1)

    abs_diff = np.abs(v1 - v2)
    weighted_err = float(np.sum(weights * np.minimum(abs_diff * 2.2, 1.0)))
    stat_sim = max(0.0, (1.0 - weighted_err) * 100.0)
    return hm_sim, stat_sim

def analyze_series_dynamics(matches_list):
    """Считает индивидуальную стабильность каждого матча, тренд изменения (Δ%) и дни отдыха."""
    valid = [m for m in matches_list if m.get("sig") is not None]
    if not valid:
        return 100.0

    def parse_d(d_str):
        try:
            return datetime.strptime(str(d_str).strip(), "%d.%m.%Y")
        except Exception:
            return datetime.min

    chron = sorted(valid, key=lambda x: parse_d(x.get("date", "")))
    n = len(chron)

    for idx, m in enumerate(chron):
        if n < 2:
            base_stab = 100.0
        else:
            others = [chron[j]["sig"] for j in range(n) if j != idx]
            scores = []
            for o_sig in others:
                hm_s, st_s = _pairwise_base_score(m["sig"], o_sig)
                scores.append(0.55 * hm_s + 0.45 * st_s)
            base_stab = float(np.mean(scores))

        rest_days = None
        if idx > 0:
            d_curr = parse_d(m.get("date", ""))
            d_prev = parse_d(chron[idx - 1].get("date", ""))
            if d_curr != datetime.min and d_prev != datetime.min:
                rest_days = max((d_curr - d_prev).days, 1)
                if rest_days <= 3:
                    base_stab = max(0.0, base_stab - 4.5)

        m["match_stability"] = round(base_stab, 1)
        m["rest_days"] = rest_days
        m["trend_delta"] = 0.0 if idx == 0 else round(m["match_stability"] - chron[idx - 1]["match_stability"], 1)

    return round(float(np.mean([m["match_stability"] for m in chron])), 1)

def compute_series_stability(sigs_list):
    wrapped = [{"sig": s} for s in sigs_list if s is not None]
    return analyze_series_dynamics(wrapped)

def compute_similarity_details(sig_base, sig_cand, stab_base=100.0, stab_cand=100.0, trend_base=0.0, trend_cand=0.0):
    """Возвращает (итоговый %, % карт, % статистики по Чирве) с учётом динамики серии."""
    hm_sim, stat_sim = _pairwise_base_score(sig_base, sig_cand)

    stab_diff = abs(float(stab_base) - float(stab_cand))
    trend_diff = abs(float(trend_base) - float(trend_cand))
    dyn_sim = max(0.0, 100.0 - (stab_diff * 1.2 + trend_diff * 1.4))

    total = 0.45 * hm_sim + 0.35 * stat_sim + 0.20 * dyn_sim
    return (
        min(max(round(total, 1), 0.0), 100.0),
        min(max(round(hm_sim, 1), 0.0), 100.0),
        min(max(round(stat_sim, 1), 0.0), 100.0),
    )

def compute_similarity(sig_base, sig_cand, stab_base=100.0, stab_cand=100.0):
    return compute_similarity_details(sig_base, sig_cand, stab_base, stab_cand)[0]
