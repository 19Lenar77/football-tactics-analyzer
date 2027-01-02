import json
import math
import os
import re
import sys
import urllib.parse
import urllib.request
import tkinter as tk
from datetime import date, datetime
from tkinter import filedialog, messagebox, ttk
import numpy as np
import pandas as pd
from flashscore_engine import build_match_signature, compute_similarity_details
from football_excel_2003 import save_football_reports

_WEATHER_CACHE = {}
_WEATHER_CONDITIONS_CACHE = {}

def get_learning_db_path():
    if getattr(sys, "frozen", False):
        base_dir = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_dir, "football_self_learning_db.csv")

def _fetch_open_meteo_factor(city_name, target_date_str=""):
    """Бесплатный Open-Meteo API (0 ключей): оценивает осадки и ветер в городе 6-го матча."""
    city = str(city_name or "").strip()
    if not city:
        return 1.0, ""
    cache_k = f"{city.lower()}_{target_date_str.strip()}"
    if cache_k in _WEATHER_CACHE:
        return _WEATHER_CACHE[cache_k]

    try:
        q = urllib.parse.quote(city)
        geo_base = "https://" + "geocoding-api." + "open-meteo.com" + "/v1/search"
        geo_url = f"{geo_base}?name={q}&count=1&language=en&format=json"
        with urllib.request.urlopen(geo_url, timeout=4) as resp:
            g_data = json.loads(resp.read().decode("utf-8"))
        results = g_data.get("results") or []
        if not results:
            _WEATHER_CACHE[cache_k] = (1.0, "")
            _WEATHER_CONDITIONS_CACHE[cache_k] = (0.0, 0.0)
            return 1.0, ""
        lat, lon = results[0]["latitude"], results[0]["longitude"]

        iso_day = ""
        m_dt = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", target_date_str.strip())
        if m_dt:
            iso_day = f"{m_dt.group(3)}-{m_dt.group(2)}-{m_dt.group(1)}"

        fc_base = "https://" + "api." + "open-meteo.com" + "/v1/forecast"

        if iso_day:
            w_url = (
                f"{fc_base}?latitude={lat}&longitude={lon}"
                f"&daily=precipitation_sum,wind_gusts_10m_max&timezone=auto&start_date={iso_day}&end_date={iso_day}"
            )
        else:
            w_url = (
                f"{fc_base}?latitude={lat}&longitude={lon}"
                f"&daily=precipitation_sum,wind_gusts_10m_max&timezone=auto&forecast_days=2"
            )

        with urllib.request.urlopen(w_url, timeout=4) as resp2:
            w_data = json.loads(resp2.read().decode("utf-8"))
        daily = w_data.get("daily") or {}
        prec_list = daily.get("precipitation_sum") or [0.0]
        gust_list = daily.get("wind_gusts_10m_max") or [0.0]
        prec = float(prec_list[0] or 0.0)
        gust = float(gust_list[0] or 0.0)
        _WEATHER_CONDITIONS_CACHE[cache_k] = (prec, gust)

        if prec >= 5.0 or gust >= 45.0:
            res = (0.78, f"тяжёлая погода в г. {city} (осадки {prec:.1f} мм, порывы ветра {gust:.0f} км/ч) нивелирует разницу в технике паса")
        elif prec >= 2.5 or gust >= 35.0:
            res = (0.89, f"влажное поле / ветер в г. {city} (осадки {prec:.1f} мм, ветер {gust:.0f} км/ч) усложняет комбинационную игру")
        else:
            res = (1.0, "")
        _WEATHER_CACHE[cache_k] = res
        return res
    except Exception:
        _WEATHER_CACHE[cache_k] = (1.0, "")
        _WEATHER_CONDITIONS_CACHE[cache_k] = (0.0, 0.0)
        return 1.0, ""

def _extract_squad_set(df_match):
    """Извлекает множество канонических ключей игроков конкретного матча (только если is_match_lineup == 1)."""
    if df_match is None or len(df_match) == 0:
        return set()
    if "is_match_lineup" in df_match.columns:
        try:
            if int(float(df_match["is_match_lineup"].dropna().iloc[0])) == 0:
                return set()
        except Exception:
            pass

    p_df = df_match[df_match["object_type"] == "player"] if "object_type" in df_match.columns else df_match
    if "event" in p_df.columns:
        p_df = p_df[p_df["event"].astype(str) != "shot"]

    if "player_key" in p_df.columns:
        unique_keys = []
        seen = set()
        for v in p_df["player_key"].dropna().tolist():
            s_val = str(v).strip().lower()
            if s_val and s_val not in ("0", "0.0", "nan", "none", "player") and s_val not in seen:
                seen.add(s_val)
                unique_keys.append(s_val)
            if len(unique_keys) >= 11:
                break
        if len(unique_keys) >= 4:
            return set(unique_keys)

    for col in ("track_id", "player_id", "id"):
        if col in p_df.columns:
            unique_ids = []
            seen = set()
            for v in p_df[col].dropna().tolist():
                try:
                    num_id = int(float(v))
                except Exception:
                    num_id = 0
                if num_id > 100 and num_id not in seen:
                    seen.add(num_id)
                    unique_ids.append(f"id_{num_id}")
                if len(unique_ids) >= 11:
                    break
            if len(unique_ids) >= 4:
                return set(unique_ids)
    return set()


def _extract_step_player_stats(df_match):
    """Извлекает поматчевый профиль каждого игрока: координаты, xT, удары, ключевые пасы, рейтинг."""
    if df_match is None or len(df_match) == 0 or "player_key" not in df_match.columns:
        return {}
    if "is_match_lineup" in df_match.columns:
        try:
            if int(float(df_match["is_match_lineup"].dropna().iloc[0])) == 0:
                return {}
        except Exception:
            pass

    p_df = df_match[df_match["object_type"] == "player"] if "object_type" in df_match.columns else df_match
    if "event" in p_df.columns:
        p_df = p_df[p_df["event"].astype(str) != "shot"]
    p_df = p_df.copy()
    p_df["pk"] = p_df["player_key"].fillna("").astype(str).str.strip().str.lower()
    p_df = p_df[~p_df["pk"].isin(["", "0", "0.0", "nan", "none", "player"])]
    if len(p_df) == 0:
        return {}

    p_df["fx"] = pd.to_numeric(p_df["field_x"], errors="coerce").fillna(52.5)
    p_df["fy"] = pd.to_numeric(p_df["field_y"], errors="coerce").fillna(34.0)
    has_shots = "p_shots" in p_df.columns
    has_kp = "p_key_passes" in p_df.columns
    has_rat = "p_rating" in p_df.columns

    total_pts = float(len(p_df))
    stats = {}
    for pk, grp in p_df.groupby("pk", sort=False):
        xs = grp["fx"].values
        ys = grp["fy"].values
        pos = str(grp["position"].iloc[0]).strip().upper() if "position" in grp.columns else "CM"
        xt_arr = np.full(len(xs), 0.012, dtype=float)
        xt_arr[(xs >= 60.0) & (75.0 > xs)] = 0.025
        xt_arr[(xs >= 75.0) & (88.5 > xs)] = 0.055
        xt_arr[(xs >= 88.5) & ((20.0 > ys) | (ys > 48.0))] = 0.075
        xt_arr[(xs >= 88.5) & (ys >= 20.0) & (48.0 >= ys)] = 0.180
        xt_arr[(xs >= 98.0) & (ys >= 25.0) & (43.0 >= ys)] = 0.280

        p_shots = float(pd.to_numeric(grp["p_shots"], errors="coerce").fillna(0.0).iloc[0]) if has_shots else 0.0
        p_kp = float(pd.to_numeric(grp["p_key_passes"], errors="coerce").fillna(0.0).iloc[0]) if has_kp else 0.0
        p_rat = float(pd.to_numeric(grp["p_rating"], errors="coerce").fillna(0.0).iloc[0]) if has_rat else 0.0

        att_cnt = int(np.sum(xs >= 70.0))
        box_cnt = int(np.sum((xs >= 88.5) & (ys >= 13.84) & (48.0 >= ys)))
        flank_cnt = int(np.sum((xs >= 65.0) & ((13.84 > ys) | (ys > 54.16))))
        xt_sum = float(np.sum(xt_arr))
        sharpness = xt_sum + 0.22 * p_shots + 0.18 * p_kp

        stats[pk] = {
            "pos": pos,
            "mean_x": float(np.mean(xs)),
            "mean_y": float(np.mean(ys)),
            "touches": int(len(grp)),
            "touch_share": float(len(grp)) / max(total_pts, 1.0),
            "xt_sum": xt_sum,
            "sharpness": sharpness,
            "p_shots": p_shots,
            "p_key_passes": p_kp,
            "p_rating": p_rat,
            "att_cnt": att_cnt,
            "box_cnt": box_cnt,
            "flank_cnt": flank_cnt,
        }
    return stats


def _compute_step_levers(df_match, raw_info, eff_xt, h_val, spread_val, gf, ga, p_stats):
    """Вычисляет 5 ортогональных тактических фишек (M1..M5) в единой нормированной шкале."""
    poss = float(raw_info.get("poss", 50.0))
    pps = float(raw_info.get("passes_per_shot", 40.0))
    line = float(raw_info.get("avg_x", 52.5))
    box = float(raw_info.get("box_pct", 5.0))
    flank_pct = float(raw_info.get("flank_att_pct", 20.0))

    # M1: Кинжальный вертикальный удар
    vert_eff = float(np.clip((44.0 - pps) / 24.0, 0.0, 1.5))
    counter_boost = 1.25 if 47.0 > poss else (0.95 if 54.0 > poss else 0.55)
    m1 = float(np.clip((eff_xt / 3.4) * (0.50 + 0.55 * vert_eff) * counter_boost, 0.0, 1.65))

    # M2: Позиционное удушение (среднее геометрическое 4 факторов без арифметического занижения)
    ctrl_f = float(np.clip((poss - 44.0) / 15.0, 0.0, 1.65))
    if ctrl_f <= 0.05:
        m2 = 0.0
    else:
        line_f = float(np.clip((line - 47.5) / 7.5, 0.25, 1.55))
        struct_f = float(np.clip((0.92 - h_val) / 0.18, 0.35, 1.45))
        box_f = float(np.clip(box / 4.8, 0.30, 1.55))
        geom_mean = (ctrl_f * line_f * struct_f * box_f) ** 0.25
        m2 = float(np.clip(geom_mean * 1.15, 0.0, 1.65))

    # M3: Асимметричный фланговый перегруз (без искусственного пола 0.15 при слабых флангах)
    dominant_flank = "center"
    if df_match is not None and len(df_match) > 0 and "field_x" in df_match.columns and "field_y" in df_match.columns:
        p_df = df_match[df_match["object_type"] == "player"] if "object_type" in df_match.columns else df_match
        xs = pd.to_numeric(p_df["field_x"], errors="coerce").fillna(52.5).values
        ys = pd.to_numeric(p_df["field_y"], errors="coerce").fillna(34.0).values
        att_m = xs >= 65.0
        if int(np.sum(att_m)) >= 5:
            y_att = ys[att_m]
            left_sh = float(np.mean(18.0 > y_att))
            right_sh = float(np.mean(y_att > 50.0))
            if left_sh > right_sh + 0.04:
                dominant_flank = "left"
            elif right_sh > left_sh + 0.04:
                dominant_flank = "right"
    flank_excess = float(np.clip((flank_pct - 21.0) / 13.0, 0.0, 1.55))
    m3 = float(np.clip(flank_excess * (0.75 + 0.25 * (eff_xt / 3.2)), 0.0, 1.55))

    # M4: Железный монолит / Антихрупкость
    compact_f = float(np.clip((41.0 - spread_val) / 10.5, 0.15, 1.6))
    low_f = float(np.clip((55.0 - line) / 8.5, 0.25, 1.55))
    clean_f = 1.40 if (ga == 0) else (1.12 if ga == 1 else (0.55 if ga >= 2 else 0.98))
    m4 = float(np.clip((0.50 + 0.65 * compact_f) * low_f * clean_f, 0.0, 1.60))

    # M5: Гравитация лидера (нормализованный порог 0.40 над базовой геометрией форвардов)
    if p_stats and len(p_stats) >= 5:
        sharps = np.array([v.get("sharpness", v["xt_sum"]) for v in p_stats.values()], dtype=float)
        tot_sh = float(np.sum(sharps))
        if tot_sh > 0:
            shares = np.sort(sharps / tot_sh)[::-1]
            top2_share = float(np.sum(shares[:2]))
            hhi = float(np.sum(shares ** 2))
            conc_f = float(np.clip((top2_share - 0.40) / 0.22, 0.0, 1.55))
            m5 = conc_f * (0.85 + 2.2 * max(0.0, hhi - 0.11)) * (eff_xt / 3.1)
            m5 = float(np.clip(m5, 0.0, 1.65))
        else:
            m5 = 0.0
    else:
        m5 = 0.0

    return {
        "M1": round(float(m1), 4),
        "M2": round(float(m2), 4),
        "M3": round(float(m3), 4),
        "M4": round(float(m4), 4),
        "M5": round(float(m5), 4),
        "dominant_flank": dominant_flank,
    }


def _compute_shannon_entropy(df_match):
    """Пространственная структура (0..1) по 24 зонам поля."""
    if df_match is None or len(df_match) == 0 or "field_x" not in df_match.columns or "field_y" not in df_match.columns:
        return 0.75
    p_df = df_match[df_match["object_type"] == "player"] if "object_type" in df_match.columns else df_match
    xs = pd.to_numeric(p_df["field_x"], errors="coerce").dropna().values
    ys = pd.to_numeric(p_df["field_y"], errors="coerce").dropna().values
    if len(xs) == 0:
        return 0.75
    hist, _, _ = np.histogram2d(xs, ys, bins=[6, 4], range=[[0, 105], [0, 68]])
    probs = hist.flatten()
    total = float(np.sum(probs))
    if total <= 0:
        return 0.75
    probs = probs[probs > 0] / total
    h_val = -float(np.sum(probs * np.log(probs)))
    return round(h_val / float(np.log(24.0)), 4)

def _compute_line_spread(df_match):
    """Расстояние (в метрах) между линией защиты и линией атаки."""
    if df_match is None or len(df_match) == 0 or "position" not in df_match.columns or "field_x" not in df_match.columns:
        return 33.0
    p_df = df_match[df_match["object_type"] == "player"] if "object_type" in df_match.columns else df_match
    defs = pd.to_numeric(p_df[p_df["position"].isin(["LB", "CB", "RB"])]["field_x"], errors="coerce").dropna()
    atts = pd.to_numeric(p_df[p_df["position"].isin(["LW", "RW", "ST"])]["field_x"], errors="coerce").dropna()
    if len(defs) == 0 or len(atts) == 0:
        return 33.0
    return round(float(atts.median() - defs.median()), 1)

def _compute_xt_and_sterility(df_match, raw_info):
    """Линейный каркас: Ожидаемая угроза зон xT (Чирва + Самптер) и индекс стерильного владения."""
    gf, ga = -1, -1
    if df_match is not None and len(df_match) > 0:
        if "goals_for" in df_match.columns and "goals_against" in df_match.columns:
            try:
                gf = int(float(df_match["goals_for"].dropna().iloc[0]))
                ga = int(float(df_match["goals_against"].dropna().iloc[0]))
            except Exception:
                gf, ga = -1, -1

    if df_match is not None and len(df_match) > 0 and "field_x" in df_match.columns and "field_y" in df_match.columns:
        p_df = df_match[df_match["object_type"] == "player"] if "object_type" in df_match.columns else df_match
        xs = pd.to_numeric(p_df["field_x"], errors="coerce").fillna(52.5).values
        ys = pd.to_numeric(p_df["field_y"], errors="coerce").fillna(34.0).values
        xt_vals = np.full(len(xs), 0.012, dtype=float)
        xt_vals[(xs >= 60.0) & (75.0 > xs)] = 0.025
        xt_vals[(xs >= 75.0) & (88.5 > xs)] = 0.055
        xt_vals[(xs >= 88.5) & ((20.0 > ys) | (ys > 48.0))] = 0.075
        xt_vals[(xs >= 88.5) & (ys >= 20.0) & (48.0 >= ys)] = 0.180
        xt_vals[(xs >= 98.0) & (ys >= 25.0) & (43.0 >= ys)] = 0.280
        xt_score = round(float(np.mean(xt_vals)) * 100.0, 2)
    else:
        az = raw_info.get("att_zone_pct", 20.0)
        bx = raw_info.get("box_pct", 5.0)
        xt_score = round(1.2 + az * 0.055 + bx * 0.16, 2)
    poss = raw_info.get("poss", 50.0)
    box = max(raw_info.get("box_pct", 3.0), 0.8)
    sterility_idx = round(poss / box, 1)
    return xt_score, sterility_idx, gf, ga


FEATURE_NAMES = {
    "M1": "Кинжальный вертикальный удар",
    "M2": "Позиционное удушение",
    "M3": "Асимметричный фланговый перегруз",
    "M4": "Железный монолит",
    "M5": "Гравитация лидера",
}


def _pretty_player_label(p_key):
    """Преобразует ключ 'saka_b_7_rw_2001' в читаемую подпись 'Saka B. (#7)'."""
    s = str(p_key or "").strip()
    if not s or s.startswith("id_"):
        return ""
    parts = s.split("_")
    surname = parts[0].capitalize()
    init_p = ""
    num_p = ""
    for tok in parts[1:]:
        if len(tok) == 1 and tok.isalpha() and not init_p:
            init_p = f" {tok.upper()}."
        elif tok.isdigit() and len(tok) <= 2 and not num_p:
            num_p = f" (#{tok})"
    return f"{surname}{init_p}{num_p}".strip()


def _parse_player_key_parts(p_key):
    """Разбирает канонический ключ на (фамилия, инициал, номер, позиция, год_рождения)."""
    parts = [t for t in str(p_key or "").strip().lower().split("_") if t]
    if not parts:
        return "", "", "", "", ""
    idx = 1
    if len(parts) >= 2 and len(parts[1]) == 1 and parts[1].isalpha():
        surname = parts[0]
        initial = parts[1]
        idx = 2
    else:
        surname = parts[0]
        initial = ""
    jersey = ""
    pos = ""
    byear = ""
    for tok in parts[idx:]:
        if tok.isdigit():
            if len(tok) == 4 and not byear:
                byear = tok
            elif len(tok) <= 2 and not jersey:
                jersey = tok
        elif tok.isalpha() and 2 <= len(tok) <= 3 and not pos:
            pos = tok
    return surname, initial, jersey, pos, byear


def _match_player_keys(key_a, key_b):
    """Нечёткое кросс-API сопоставление: совпадает фамилия+инициал И (номер ИЛИ позиция ИЛИ год рождения)."""
    if not key_a or not key_b:
        return False
    if key_a == key_b:
        return True
    sur_a, init_a, num_a, pos_a, yr_a = _parse_player_key_parts(key_a)
    sur_b, init_b, num_b, pos_b, yr_b = _parse_player_key_parts(key_b)
    if not sur_a or sur_a != sur_b:
        return False
    if init_a and init_b and init_a != init_b:
        return False
    if not init_a or not init_b:
        return bool((yr_a and yr_b and yr_a == yr_b) or (num_a and num_b and num_a == num_b))
    if yr_a and yr_b and yr_a == yr_b:
        return True
    if num_a and num_b and num_a == num_b:
        return True
    if pos_a and pos_b and pos_a == pos_b:
        return True
    if (not num_a and not pos_a and not yr_a) or (not num_b and not pos_b and not yr_b):
        return True
    return False

def _compute_zone_grid_6x4(df_match):
    """Нормированная матрица присутствия 6x4 на поле 105x68 м."""
    if df_match is None or len(df_match) == 0 or "field_x" not in df_match.columns or "field_y" not in df_match.columns:
        return np.full((6, 4), 1.0 / 24.0)
    p_df = df_match[df_match["object_type"] == "player"] if "object_type" in df_match.columns else df_match
    xs = pd.to_numeric(p_df["field_x"], errors="coerce").dropna().values
    ys = pd.to_numeric(p_df["field_y"], errors="coerce").dropna().values
    if len(xs) == 0:
        return np.full((6, 4), 1.0 / 24.0)
    hist, _, _ = np.histogram2d(xs, ys, bins=[6, 4], range=[[0, 105], [0, 68]])
    s = float(np.sum(hist))
    return (hist / s) if s > 0 else np.full((6, 4), 1.0 / 24.0)


def _calendar_week_positions(step_records):
    dates = []
    for step in step_records:
        value = step.get("dt")
        try:
            parsed = pd.to_datetime(value, errors="coerce")
        except (TypeError, ValueError, OverflowError):
            parsed = pd.NaT
        if pd.isna(parsed) or parsed == pd.Timestamp.min:
            return np.arange(len(step_records), dtype=float)
        dates.append(parsed)

    if not dates:
        return np.array([], dtype=float)
    first_date = dates[0]
    t_weeks = np.array(
        [(step_date - first_date).days / 7.0 for step_date in dates],
        dtype=float,
    )
    if len(np.unique(t_weeks)) != len(t_weeks):
        return np.arange(len(step_records), dtype=float)
    return t_weeks


def _linear_trend_slope(t_values, values):
    if len(values) < 2:
        return 0.0
    t_values = np.asarray(t_values, dtype=float)
    values = np.asarray(values, dtype=float)
    centered_t = t_values - np.mean(t_values)
    denominator = float(np.sum(centered_t ** 2))
    return (
        float(np.sum(centered_t * (values - np.mean(values))) / denominator)
        if denominator > 0 else 0.0
    )


def _build_squad_interaction_graph(seq_steps):
    """Направленный граф 11 игроков (Защита -> Центр -> Атака) с учётом продуктивности Q(v)."""
    agg = {}
    match_appearances = {}
    canon_map = {}
    n_games = max(len(seq_steps), 1)

    for idx_m, st in enumerate(seq_steps):
        p_stats = st.get("player_stats", {})
        for raw_pk, info in p_stats.items():
            matched_k = ""
            for existing_k in agg:
                if _match_player_keys(raw_pk, existing_k):
                    matched_k = existing_k
                    break
            pk = matched_k if matched_k else raw_pk
            canon_map[raw_pk] = pk
            match_appearances.setdefault(pk, set()).add(idx_m)

            if pk not in agg:
                agg[pk] = {
                    "pos": info["pos"],
                    "xs": [],
                    "ys": [],
                    "xt_sum": 0.0,
                    "sharpness": 0.0,
                    "p_shots": 0.0,
                    "p_key_passes": 0.0,
                    "ratings": [],
                    "att_cnt": 0,
                    "box_cnt": 0,
                    "flank_cnt": 0,
                    "touches": 0,
                }
            agg[pk]["xs"].append(info["mean_x"])
            agg[pk]["ys"].append(info["mean_y"])
            agg[pk]["xt_sum"] += info["xt_sum"]
            agg[pk]["sharpness"] += info.get("sharpness", info["xt_sum"])
            agg[pk]["p_shots"] += info.get("p_shots", 0.0)
            agg[pk]["p_key_passes"] += info.get("p_key_passes", 0.0)
            if info.get("p_rating", 0.0) > 0:
                agg[pk]["ratings"].append(info["p_rating"])
            agg[pk]["att_cnt"] += info["att_cnt"]
            agg[pk]["box_cnt"] += info["box_cnt"]
            agg[pk]["flank_cnt"] += info["flank_cnt"]
            agg[pk]["touches"] += info["touches"]

    week_positions = _calendar_week_positions(seq_steps)
    lineups = [
        {
            canon_map.get(raw_pk, raw_pk)
            for raw_pk in st.get("player_stats", {})
        }
        for st in seq_steps
    ]
    adjacent_coherence = []
    for idx in range(1, len(lineups)):
        previous, current = lineups[idx - 1], lineups[idx]
        if previous and current:
            adjacent_coherence.append(
                len(previous & current) / float(len(previous | current))
            )
    mean_coherence = float(np.mean(adjacent_coherence)) if adjacent_coherence else 0.0

    core_quality = []
    for st in seq_steps:
        player_stats = st.get("player_stats", {})
        qualities = [
            float(info.get("sharpness", info.get("xt_sum", 0.0)))
            for info in player_stats.values()
        ]
        if qualities:
            core_quality.append(float(np.mean(qualities)))
        else:
            core_quality.append(0.0)
    positive_quality = [quality for quality in core_quality if quality > 0]
    quality_mean = float(np.mean(positive_quality)) if positive_quality else 0.0
    human_indices = []
    human_scores = []
    for idx, st in enumerate(seq_steps):
        if not lineups[idx]:
            continue
        if idx == 0:
            jacc = mean_coherence
        elif lineups[idx - 1]:
            previous, current = lineups[idx - 1], lineups[idx]
            jacc = len(previous & current) / float(len(previous | current))
        else:
            jacc = 0.0
        q_core = core_quality[idx] / quality_mean if quality_mean > 0 else 1.0
        coh = float(np.clip((48.0 - st.get("spread", 48.0)) / 16.0, 0.35, 1.15))
        human_indices.append(idx)
        human_scores.append(0.45 * jacc + 0.35 * q_core + 0.20 * coh)

    sample_conf = min(max((len(seq_steps) - 1) / 4.0, 0.25), 1.0)
    human_slope = _linear_trend_slope(
        [week_positions[idx] for idx in human_indices], human_scores
    )
    gamma_human = (
        float(np.clip(human_slope / max(float(np.mean(human_scores)), 0.35), -0.50, 0.50))
        * sample_conf
        if human_scores else 0.0
    )

    if len(agg) < 5:
        return {
            "has_graph": False,
            "bridge_key": "",
            "bridge_label": "",
            "bridge_alive": True,
            "bridge_share": 0.0,
            "graph_integrity": 1.0,
            "nodes": {},
            "new_blood_cnt": 0,
            "new_blood_quality": 1.0,
            "gamma_human": gamma_human,
        }

    ranked_pks = sorted(
        agg.keys(),
        key=lambda k: (len(match_appearances[k]), agg[k]["sharpness"], agg[k]["touches"]),
        reverse=True,
    )[:14]

    nodes = {}
    total_team_sharpness = 0.0
    for pk in ranked_pks:
        d = agg[pk]
        apps = max(len(match_appearances[pk]), 1)
        avg_shots = d["p_shots"] / float(apps)
        avg_kp = d["p_key_passes"] / float(apps)
        avg_rat = float(np.mean(d["ratings"])) if d["ratings"] else 0.0
        rat_bonus = max(0.0, avg_rat - 6.5) * 0.35 if avg_rat > 0 else 0.0
        q_prod = 1.0 + 0.18 * avg_shots + 0.15 * avg_kp + rat_bonus
        total_team_sharpness += d["sharpness"]

        nodes[pk] = {
            "pos": d["pos"],
            "x": float(np.mean(d["xs"])),
            "y": float(np.mean(d["ys"])),
            "xt_sum": d["xt_sum"],
            "sharpness": d["sharpness"],
            "q_prod": round(float(q_prod), 3),
            "att_cnt": d["att_cnt"],
            "box_cnt": d["box_cnt"],
            "flank_cnt": d["flank_cnt"],
            "touches": d["touches"],
            "apps": apps,
        }

    for pk in nodes:
        nodes[pk]["sharp_share"] = nodes[pk]["sharpness"] / max(total_team_sharpness, 1e-6)

    l0 = [k for k, v in nodes.items() if 42.0 > v["x"] and v["pos"] != "GK"]
    l1 = [k for k, v in nodes.items() if 42.0 <= v["x"] < 68.0]
    l2 = [k for k, v in nodes.items() if v["x"] >= 68.0]

    if not l0 or not l1 or not l2:
        by_x = sorted([k for k, v in nodes.items() if v["pos"] != "GK"], key=lambda k: nodes[k]["x"])
        third = max(len(by_x) // 3, 1)
        l0 = by_x[:third]
        l1 = by_x[third:2 * third]
        l2 = by_x[2 * third:]

    def edge_weight(u, v):
        dx = nodes[v]["x"] - nodes[u]["x"]
        if 2.0 > dx:
            return 0.0
        dy = abs(nodes[v]["y"] - nodes[u]["y"])
        co_games = len(match_appearances[u] & match_appearances[v]) / float(n_games)
        spatial_aff = float(np.exp(-0.045 * dy) * np.exp(-0.015 * max(0.0, dx - 28.0)))
        act_u = np.log1p(nodes[u]["touches"] / float(n_games)) * nodes[u]["q_prod"]
        act_v = np.log1p(nodes[v]["sharpness"] * 10.0 + nodes[v]["att_cnt"]) * nodes[v]["q_prod"]
        return spatial_aff * (0.4 + 0.6 * co_games) * act_u * act_v

    path_flow = {k: 0.0 for k in nodes}
    total_flow = 0.0
    for u in l0:
        for m_node in l1:
            w_um = edge_weight(u, m_node)
            if 0.0 >= w_um:
                continue
            for v in l2:
                w_mv = edge_weight(m_node, v)
                if 0.0 >= w_mv:
                    continue
                fl = w_um * w_mv * nodes[m_node]["q_prod"]
                path_flow[m_node] += fl
                total_flow += fl

    bridge_key = ""
    if total_flow > 0.0 and l1:
        bridge_key = max(l1, key=lambda k: path_flow[k])
    elif l1:
        bridge_key = max(l1, key=lambda k: nodes[k]["touches"] * nodes[k]["q_prod"])

    last_pstats = seq_steps[-1].get("player_stats", {})
    last_raw_keys = list(last_pstats.keys())
    last_canon_set = set()
    last_by_canon = {}
    for rk in last_raw_keys:
        ck = canon_map.get(rk, rk)
        for existing_k in nodes:
            if _match_player_keys(rk, existing_k):
                ck = existing_k
                break
        last_canon_set.add(ck)
        last_by_canon[ck] = last_pstats[rk]

    bridge_alive = True
    if bridge_key and len(last_canon_set) >= 4:
        if bridge_key not in last_canon_set:
            bridge_alive = False
        else:
            bx0, by0 = nodes[bridge_key]["x"], nodes[bridge_key]["y"]
            bx1, by1 = last_by_canon[bridge_key]["mean_x"], last_by_canon[bridge_key]["mean_y"]
            if np.hypot(bx1 - bx0, by1 - by0) > 18.5:
                bridge_alive = False

    alive_flow = 0.0
    if total_flow > 0.0 and len(last_canon_set) >= 4:
        for u in l0:
            if u not in last_canon_set:
                continue
            for m_node in l1:
                if m_node not in last_canon_set:
                    continue
                w_um = edge_weight(u, m_node)
                for v in l2:
                    if v not in last_canon_set:
                        continue
                    alive_flow += w_um * edge_weight(m_node, v) * nodes[m_node]["q_prod"]
        graph_integrity = float(np.clip(alive_flow / total_flow, 0.35, 1.0))
    else:
        graph_integrity = 1.0 if bridge_alive else 0.62

    early_pks = set()
    for st in seq_steps[:-2]:
        for rk in st.get("player_stats", {}):
            early_pks.add(canon_map.get(rk, rk))
    late_pks = set()
    for st in seq_steps[-2:]:
        for rk in st.get("player_stats", {}):
            late_pks.add(canon_map.get(rk, rk))

    new_blood_keys = [k for k in (late_pks - early_pks) if early_pks]
    new_blood_cnt = len(new_blood_keys)
    new_blood_q = float(np.mean([nodes[k]["q_prod"] for k in new_blood_keys if k in nodes])) if new_blood_keys else 1.0

    return {
        "has_graph": True,
        "bridge_key": bridge_key,
        "bridge_label": _pretty_player_label(bridge_key),
        "bridge_alive": bridge_alive,
        "bridge_share": round(nodes[bridge_key]["sharp_share"], 3) if bridge_key in nodes else 0.0,
        "graph_integrity": round(graph_integrity, 3),
        "nodes": nodes,
        "canon_map": canon_map,
        "new_blood_cnt": new_blood_cnt,
        "new_blood_quality": round(new_blood_q, 3),
        "gamma_human": gamma_human,
    }



def _calendar_days_between(last_match_date, next_match_date):
    def parse(value):
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        text = str(value or "").strip()
        for date_format in ("%d.%m.%Y", "%Y-%m-%d"):
            try:
                return datetime.strptime(text[:10], date_format).date()
            except ValueError:
                continue
        return None

    last_date = parse(last_match_date)
    next_date = parse(next_match_date)
    return (next_date - last_date).days if last_date and next_date else None


def _select_main_feature_and_human_factor(
    step_records, w_steps, graph_info, spread_late, eff_xt_w, upcoming_match_date=None
):
    """Определяет главную фишку команды r*, тренд gamma и нелинейный множитель состава eta_human."""
    n = len(step_records)
    keys = ["M1", "M2", "M3", "M4", "M5"]

    w_feats = {}
    for k in keys:
        acc = 0.0
        for wk, st in zip(w_steps, step_records):
            val = st["levers"][k]
            res_mult = 1.0
            if st["gf"] >= 0 and st["ga"] >= 0:
                if st["gf"] > st["ga"]:
                    res_mult = 1.18
                elif st["gf"] == st["ga"]:
                    res_mult = 1.02
                else:
                    res_mult = 0.84
            acc += wk * val * res_mult
        w_feats[k] = round(float(acc), 4)

    r_star = max(keys, key=lambda k: w_feats[k])
    series_r = np.array([st["levers"][r_star] for st in step_records], dtype=float)
    if n >= 2:
        t_weeks = _calendar_week_positions(step_records)
        slope = _linear_trend_slope(t_weeks, series_r)
        sample_conf = min(max((n - 1) / 4.0, 0.25), 1.0)
        gamma = (
            float(np.clip(slope / max(float(np.mean(series_r)), 0.35), -0.65, 0.65))
            * sample_conf
        )
    else:
        gamma = 0.0

    carrier_keys = []
    leader_label = ""
    nodes = graph_info.get("nodes", {})
    canon_map = graph_info.get("canon_map", {})
    if nodes:
        if r_star == "M1":
            ranked = sorted(nodes.keys(), key=lambda pk: nodes[pk]["sharpness"] * (1.0 + 0.1 * nodes[pk]["att_cnt"]), reverse=True)
        elif r_star == "M2":
            ranked = sorted(nodes.keys(), key=lambda pk: (nodes[pk]["touches"] * nodes[pk]["q_prod"]) if 42.0 <= nodes[pk]["x"] <= 72.0 else 0, reverse=True)
        elif r_star == "M3":
            ranked = sorted(nodes.keys(), key=lambda pk: nodes[pk]["flank_cnt"] * nodes[pk]["q_prod"], reverse=True)
        elif r_star == "M4":
            ranked = sorted(nodes.keys(), key=lambda pk: (nodes[pk]["touches"] * nodes[pk]["q_prod"]) if 45.0 > nodes[pk]["x"] and nodes[pk]["pos"] != "GK" else 0, reverse=True)
        else:
            ranked = sorted(nodes.keys(), key=lambda pk: nodes[pk]["sharpness"], reverse=True)
        carrier_keys = [pk for pk in ranked[:2] if pk]
        if carrier_keys:
            leader_label = _pretty_player_label(carrier_keys[0])

    last_raw_keys = list(step_records[-1].get("player_stats", {}).keys())
    last_canon_set = set()
    for rk in last_raw_keys:
        ck = canon_map.get(rk, rk)
        for existing_k in nodes:
            if _match_player_keys(rk, existing_k):
                ck = existing_k
                break
        last_canon_set.add(ck)

    carriers_alive = True
    missing_carrier_label = ""
    missing_share = 0.0
    if carrier_keys and len(last_canon_set) >= 4:
        missing = [pk for pk in carrier_keys if pk not in last_canon_set]
        if missing:
            carriers_alive = False
            missing_carrier_label = _pretty_player_label(missing[0])
            missing_share = sum(nodes[pk].get("sharp_share", 0.15) for pk in missing if pk in nodes)

    eta_human = 1.0
    human_notes = []
    rest_days = _calendar_days_between(
        step_records[-1].get("date", "") if step_records else "",
        upcoming_match_date,
    )
    dense_schedule = rest_days is not None and 0 <= rest_days <= 4
    rotation_penalties = []

    if graph_info.get("has_graph"):
        if not graph_info.get("bridge_alive", True):
            b_sh = graph_info.get("bridge_share", 0.15)
            bridge_penalty = float(np.clip(1.0 - 0.75 * max(b_sh, 0.22), 0.65, 0.84))
            b_lbl = graph_info.get("bridge_label") or "связующий игрок"
            rotation_penalties.append((
                bridge_penalty,
                f"выпал ключевой связующий игрок {b_lbl} ({b_sh*100:.0f}% остроты)",
            ))
        elif 0.82 > graph_info.get("graph_integrity", 1.0):
            rotation_penalties.append((
                float(np.clip(graph_info["graph_integrity"], 0.74, 0.95)),
                "частично нарушена сыгранность связок в 5-м туре",
            ))

    if not carriers_alive:
        pen_c = float(np.clip(1.0 - 0.65 * max(missing_share, 0.18), 0.70, 0.88))
        carrier_note = (
            f"вероятный тактический отдых носителя главной фишки {missing_carrier_label} "
            "перед следующим матчем"
            if dense_schedule else
            f"не вышел носитель главной фишки {missing_carrier_label}"
        )
        rotation_penalties.append((pen_c, carrier_note))

    if spread_late > 72.5:
        spread_pen = float(np.exp(-0.045 * (spread_late - 72.5)))
        rotation_penalties.append((
            spread_pen,
            f"растянутые линии ({spread_late:.1f}м) ослабили командную связность",
        ))

    if rotation_penalties:
        strongest_penalty, strongest_note = min(rotation_penalties, key=lambda item: item[0])
        eta_human *= strongest_penalty
        human_notes.append(strongest_note)

    nb_cnt = graph_info.get("new_blood_cnt", 0)
    nb_q = graph_info.get("new_blood_quality", 1.0)
    if nb_cnt >= 2 and nb_q > 1.15 and gamma > 0.10 and graph_info.get("bridge_alive", True):
        eta_human *= 1.14
        human_notes.append("продуктивная свежая кровь усилила игровой ритм")

    gamma_human = float(graph_info.get("gamma_human", 0.0))
    eta_human = float(np.clip(
        eta_human * (1.0 + 0.25 * gamma_human), 0.80, 1.22
    ))
    if gamma_human <= -0.14:
        human_notes.append("нарастает выгорание и рассинхрон костяка от тура к туру")
    elif gamma_human >= 0.14:
        human_notes.append("сыгранность и тонус лидеров растут от игры к игре")

    eta_human = float(np.clip(eta_human, 0.80, 1.22))
    if dense_schedule and eta_human < 1.0:
        eta_human = 1.0 - 0.5 * (1.0 - eta_human)
    eta_human = round(float(np.clip(eta_human, 0.80, 1.22)), 3)
    f_final = round(float(w_feats[r_star] * eta_human * (1.0 + 0.45 * gamma)), 4)

    flanks = [st["levers"]["dominant_flank"] for st in step_records[-3:]]
    dom_flank = max(set(flanks), key=flanks.count) if flanks else "center"

    if not human_notes:
        b_lbl = graph_info.get("bridge_label", "")
        if b_lbl and leader_label and leader_label != b_lbl:
            human_notes.append(f"связующий {b_lbl} и лидер {leader_label} в строю")
        elif b_lbl:
            human_notes.append(f"связующий {b_lbl} и костяк в строю")
        else:
            last_ln = round(float(step_records[-1]["raw"].get("avg_x", 52.5)), 1)
            human_notes.append(f"компактный блок ({spread_late:.1f}м, линия {last_ln}м)")

    return {
        "r_star": r_star,
        "feature_name": FEATURE_NAMES[r_star],
        "w_feats": w_feats,
        "gamma": round(gamma, 3),
        "eta_human": eta_human,
        "f_final": f_final,
        "bridge_label": graph_info.get("bridge_label", ""),
        "leader_label": leader_label,
        "bridge_alive": graph_info.get("bridge_alive", True),
        "carriers_alive": carriers_alive,
        "rest_days_to_next_match": rest_days,
        "calendar_eta_adjusted": dense_schedule,
        "human_note": "; ".join(human_notes),
        "dom_flank": dom_flank,
    }


def summarize_accuracy(hist_df):
    """Честный подсчёт точности и байесовская самокалибровка весов по завершённым матчам базы."""
    w = {
        "w_eff": 1.00, "w_xt": 1.35, "w_goals": 1.20,
        "trap_line": 54.5, "bus_line": 51.5,
        "theta_att": 0.45, "theta_def": 0.35, "pi0": 0.05,
    }
    if hist_df is None or hist_df.empty or "Факт счёт" not in hist_df.columns:
        return w, "Готов к анализу (5 фишек + Граф составов + Погода) | 0 завершённых матчей"

    valid_mask = (
        hist_df["Дата"].astype(str).str.strip().ne("") &
        hist_df["Факт счёт"].astype(str).str.strip().str.match(r"^\d+:\d+$")
    )
    played = hist_df[valid_mask].copy()
    if played.empty:
        return w, "Готов к анализу (5 фишек + Граф составов + Погода) | 0 завершённых матчей"

    draw_count = 0
    att_x, att_g, def_x, def_g = [], [], [], []
    for _, row in played.iterrows():
        try:
            gf, ga = [int(x) for x in str(row["Факт счёт"]).split(":")]
            draw_count += int(gf == ga)
            for side, goals, against in (("А", gf, ga), ("Б", ga, gf)):
                own_xt = float(str(row.get(f"{side}: xT", "0")).replace(",", "."))
                opp = "Б" if side == "А" else "А"
                opp_xt = float(str(row.get(f"{opp}: xT", "0")).replace(",", "."))
                att_x.append(own_xt)
                att_g.append(goals)
                def_x.append(opp_xt)
                def_g.append(against)
        except Exception:
            continue
    if len(played) >= 15:
        w["pi0"] = float(np.clip((15.0 * 0.05 + draw_count) / (15.0 + len(played)), 0.02, 0.25))
    if len(att_x) >= 3 and np.std(att_x) > 1e-9 and np.std(def_x) > 1e-9:
        att_corr = float(np.corrcoef(att_x, att_g)[0, 1])
        def_corr = float(np.corrcoef(def_x, def_g)[0, 1])
        if math.isfinite(att_corr):
            w["theta_att"] = float(np.clip(0.45 + 0.10 * att_corr * len(att_x) / (len(att_x) + 10.0), 0.30, 0.60))
        if math.isfinite(def_corr):
            w["theta_def"] = float(np.clip(0.35 + 0.10 * def_corr * len(def_x) / (len(def_x) + 10.0), 0.20, 0.50))

    chk_col = played["Проверка"].astype(str) if "Проверка" in played.columns else pd.Series([], dtype=str)
    hits = int(chk_col.str.contains("✅", na=False).sum())
    misses = int(chk_col.str.contains("❌", na=False).sum())
    active = hits + misses

    # Реальная адаптация весов по завершённым играм базы (начиная с 3 игр)
    xt_hits = 0
    zone_hits = 0
    eval_cnt = 0
    for _, r in played.iterrows():
        try:
            ga, gb = [int(x) for x in str(r["Факт счёт"]).split(":")]
            xta = float(str(r.get("А: xT", "0")).replace("'", "").replace(",", "."))
            xtb = float(str(r.get("Б: xT", "0")).replace("'", "").replace(",", "."))
            aza = float(str(r.get("А: ЗА<=35м %", "0")).replace("'", "").replace(",", ".")) + 2.0 * float(str(r.get("А: Штрафная %", "0")).replace("'", "").replace(",", "."))
            azb = float(str(r.get("Б: ЗА<=35м %", "0")).replace("'", "").replace(",", ".")) + 2.0 * float(str(r.get("Б: Штрафная %", "0")).replace("'", "").replace(",", "."))
            if (xta > xtb and ga >= gb) or (xtb > xta and gb >= ga):
                xt_hits += 1
            if (aza > azb and ga >= gb) or (azb > aza and gb >= ga):
                zone_hits += 1
            eval_cnt += 1
        except Exception:
            continue

    if eval_cnt >= 3:
        alpha = min(eval_cnt / 25.0, 0.55)
        acc_xt = xt_hits / float(eval_cnt)
        acc_zn = zone_hits / float(eval_cnt)
        w["w_xt"] = round((1.0 - alpha) * 1.35 + alpha * (0.95 + acc_xt * 0.85), 2)
        w["w_eff"] = round((1.0 - alpha) * 1.00 + alpha * (0.75 + acc_zn * 0.65), 2)

    if active == 0:
        return w, f"Готов к анализу | Завершено игр: {len(played)}"
    acc = hits / active * 100.0
    return w, f"Точность: {hits} из {active} ({acc:.1f}%) | Веса: xT={w['w_xt']}, Зоны={w['w_eff']} | Игр: {len(played)}"


def _robust_iqr(values):
    vals = np.asarray(values, dtype=float)
    vals = vals[np.isfinite(vals)]
    return float(np.percentile(vals, 75) - np.percentile(vals, 25)) if len(vals) else 0.0


def _physical_line_geometry(df_match, raw, spread_val):
    positions = {"D": ("LB", "CB", "RB"), "M": ("LM", "CM", "RM"), "A": ("LW", "RW", "ST")}
    available = {"D": [], "M": [], "A": []}
    all_x = []
    if df_match is not None and len(df_match) and "field_x" in df_match.columns:
        players = df_match[df_match["object_type"] == "player"] if "object_type" in df_match.columns else df_match
        x_values = pd.to_numeric(players["field_x"], errors="coerce")
        x_values = x_values[(x_values >= 0.0) & (x_values <= 105.0)]
        all_x = x_values.tolist()
        if "position" in players.columns:
            for line, roles in positions.items():
                line_x = pd.to_numeric(
                    players.loc[players["position"].astype(str).str.upper().isin(roles), "field_x"],
                    errors="coerce",
                )
                available[line] = line_x[(line_x >= 0.0) & (line_x <= 105.0)].tolist()

    avg_x = float(np.clip(raw.get("avg_x", 52.5), 0.0, 105.0))
    spread = max(0.0, float(spread_val))
    fallback = {
        "D": float(np.clip(avg_x - spread / 2.0, 0.0, 105.0)),
        "M": avg_x,
        "A": float(np.clip(avg_x + spread / 2.0, 0.0, 105.0)),
    }
    x_lines = {
        line: float(np.median(available[line])) if available[line] else fallback[line]
        for line in ("D", "M", "A")
    }
    x_c = float(np.mean(all_x)) if all_x else avg_x
    d_value = max(x_lines["A"] - x_lines["M"], x_lines["M"] - x_lines["D"], 5.0)
    c_value = float(np.clip(1.0 - d_value / 70.0, 0.25, 0.90)) * (
        1.0 - 0.35 * abs(x_c - 52.5) / 52.5
    )
    return d_value, c_value, x_lines, x_c


def analyze_team_steps(items_list, w, upcoming_match_date=None):
    """Симметричный анализ серии (3..5 игр снизу вверх): составы + баланс атаки/обороны + нелинейный шум."""

    seq = sorted(items_list, key=lambda x: x["dt"])[-5:]
    n = len(seq)

    dts = [m["dt"] for m in seq if m["dt"] != pd.Timestamp.min]
    if len(dts) >= 2:
        gaps = [(dts[i + 1] - dts[i]).days for i in range(len(dts) - 1) if (dts[i + 1] - dts[i]).days > 0]
        avg_rest_days = round(float(np.mean(gaps)), 1) if gaps else 6.5
    else:
        avg_rest_days = 6.5
    is_fatigued = (4.2 >= avg_rest_days and n >= 4)

    step_records = []
    squads = []
    for m in seq:
        raw = m["sig"]["raw_info"]
        df_m = m.get("df")
        xt_val, ster_val, gf, ga = _compute_xt_and_sterility(df_m, raw)
        h_val = _compute_shannon_entropy(df_m)
        spread_val = _compute_line_spread(df_m)
        sq_set = _extract_squad_set(df_m)
        p_stats = _extract_step_player_stats(df_m)
        z_grid = _compute_zone_grid_6x4(df_m)
        squads.append(sq_set)


        # Если в CSV из Colab записана архивная погода шага — компенсируем просадку xT от ливня/ветра
        step_w_mult = 1.0
        if df_m is not None and len(df_m) > 0:
            try:
                p_past = float(df_m["weather_precip"].dropna().iloc[0]) if "weather_precip" in df_m.columns else 0.0
                g_past = float(df_m["weather_wind"].dropna().iloc[0]) if "weather_wind" in df_m.columns else 0.0
                if p_past >= 5.0 or g_past >= 45.0:
                    step_w_mult = 1.12
                elif p_past >= 2.5 or g_past >= 35.0:
                    step_w_mult = 1.06
            except Exception:
                step_w_mult = 1.0

        az = raw.get("att_zone_pct", 0.0)
        box = raw.get("box_pct", 0.0)
        pps = raw.get("passes_per_shot", 40.0)
        passes = raw.get("passes", 360.0)
        line = raw.get("avg_x", 52.5)

        tau_val = passes / (100.0 * max(xt_val * np.sqrt(max(box, 0.5)), 0.5))

        eff_xt = round(xt_val * step_w_mult, 2)
        if gf >= 0 and ga >= 0 and ga > gf and eff_xt > 2.8:
            eff_xt = round(2.8 + (eff_xt - 2.8) * 0.45, 2)

        c1 = (az >= 16.0 or eff_xt >= 3.1)
        c2 = (box >= 3.2)
        c3 = (42.0 >= pps) or (47.5 >= line and 46.0 >= pps)
        passed = int(c1) + int(c2) + int(c3)
        is_ok = (passed >= 2)

        goal_bonus = 0.0
        if gf >= 0 and ga >= 0:
            goal_bonus = w["w_goals"] * ((gf - ga) * 1.4 + (1.0 if gf >= 2 else (-0.8 if gf == 0 else 0.0)))

        step_score = (
            w["w_eff"] * (az * 0.80 + box * 2.05) +
            w["w_xt"] * eff_xt * 2.25 +
            goal_bonus -
            max(0.0, pps - 36.0) * 0.20 -
            max(0.0, ster_val - 16.0) * 0.22
        )
        step_levers = _compute_step_levers(df_m, raw, eff_xt, h_val, spread_val, gf, ga, p_stats)
        step_records.append({
            "dt": m["dt"],
            "date": m["date"],
            "team": m["team"],
            "df": df_m,
            "sig": m["sig"],
            "raw": raw,
            "xt": xt_val,
            "eff_xt": eff_xt,
            "sterility": ster_val,
            "entropy": h_val,
            "spread": spread_val,
            "tau": tau_val,
            "gf": gf,
            "ga": ga,
            "passed_cnt": passed,
            "is_chirva": is_ok,
            "score": round(float(step_score), 2),
            "player_stats": p_stats,
            "zone_grid": z_grid,
            "levers": step_levers,
        })

    line_values = [
        _physical_line_geometry(s.get("df"), s["raw"], s["spread"])
        for s in step_records
    ]
    x1 = np.asarray([float(s["raw"].get("att_zone_pct", 22.0) or 0.0) for s in step_records])
    x2 = np.asarray([
        float(s["raw"].get("box_pct", 9.5) or 0.0) +
        0.35 * float(s["raw"].get("shots", 0.0) or 0.0)
        for s in step_records
    ])
    n0_iqr = 2.0
    med_x1, med_x2 = float(np.median(x1)), float(np.median(x2))
    iqr_x1 = (n0_iqr * 6.0 + n * _robust_iqr(x1)) / (n0_iqr + n)
    iqr_x2 = (n0_iqr * 3.2 + n * _robust_iqr(x2)) / (n0_iqr + n)
    z1 = np.clip((x1 - med_x1) / (iqr_x1 + 1e-6), -2.5, 2.5)
    z2 = np.clip((x2 - med_x2) / (iqr_x2 + 1e-6), -2.5, 2.5)
    var1 = iqr_x1 / (abs(med_x1) + 1.0)
    var2 = iqr_x2 / (abs(med_x2) + 1.0)
    inv1, inv2 = 1.0 / max(var1, 1e-6), 1.0 / max(var2, 1e-6)
    weight1, weight2 = inv1 / (inv1 + inv2), inv2 / (inv1 + inv2)
    h_values = weight1 * z1 + weight2 * z2

    c_values = np.asarray([entry[1] for entry in line_values], dtype=float)
    med_c = float(np.median(c_values))
    iqr_c = (n0_iqr * 0.12 + n * _robust_iqr(c_values)) / (n0_iqr + n)
    z_c = np.clip((c_values - med_c) / (iqr_c + 1e-6), -2.5, 2.5)
    h_iqr, c_iqr = _robust_iqr(h_values), _robust_iqr(c_values)
    h_var = h_iqr / (abs(float(np.median(h_values))) + 1.0)
    c_var = c_iqr / (abs(med_c) + 1.0)
    inv_h, inv_c = 1.0 / max(h_var, 1e-6), 1.0 / max(c_var, 1e-6)
    weight_h, weight_c = inv_h / (inv_h + inv_c), inv_c / (inv_h + inv_c)
    i_raw = weight_h * h_values + weight_c * z_c
    intensity = np.exp(0.35 * np.clip(i_raw, -2.5, 2.5))

    dt_hours_values = []
    recovery_values = []
    f_values = []
    for i, record in enumerate(step_records):
        if i == 0:
            dt_hours = 144.0
        elif record["dt"] == pd.Timestamp.min or step_records[i - 1]["dt"] == pd.Timestamp.min:
            dt_hours = 144.0
        else:
            dt_hours = max(0.0, float((record["dt"] - step_records[i - 1]["dt"]).total_seconds()) / 3600.0)
        if i > 0 and squads[i] and squads[i - 1]:
            union = len(squads[i] | squads[i - 1])
            jaccard = len(squads[i] & squads[i - 1]) / float(union) if union else 0.0
            squad_refresh = 1.0 - jaccard
        else:
            squad_refresh = 0.15
        r_base = 1.0 / (1.0 + math.exp(-0.065 * (dt_hours - 66.0)))
        recovery = r_base + (1.0 - r_base) * squad_refresh * math.exp(-dt_hours / 72.0)
        f_value = round(float(recovery * intensity[i]), 4)
        d_value, c_value, x_lines, x_c = line_values[i]
        record.update({
            "F_t": f_value,
            "D_t": float(d_value),
            "C_t": float(c_value),
            "H_t": float(h_values[i]),
            "R_t": float(recovery),
            "dt_hours": float(dt_hours),
            "x_D": float(x_lines["D"]),
            "x_M": float(x_lines["M"]),
            "x_A": float(x_lines["A"]),
            "x_c": float(x_c),
        })
        dt_hours_values.append(dt_hours)
        recovery_values.append(recovery)
        f_values.append(f_value)

    f_array = np.asarray(f_values, dtype=float)
    date_values = [
        (record["dt"] - step_records[0]["dt"]).total_seconds() / 86400.0
        if record["dt"] != pd.Timestamp.min and step_records[0]["dt"] != pd.Timestamp.min
        else float(i)
        for i, record in enumerate(step_records)
    ]
    x_dates = np.asarray(date_values, dtype=float)
    if n >= 2 and float(np.sum((x_dates - np.mean(x_dates)) ** 2)) > 1e-9:
        slope = float(np.polyfit(x_dates, f_array, 1)[0])
        fit = np.polyval(np.polyfit(x_dates, f_array, 1), x_dates)
        residual_df = max(n - 2, 1)
        residual_var = float(np.sum((f_array - fit) ** 2) / residual_df)
        residual_var_post = (residual_df * residual_var + 2.0 * 0.12 ** 2) / (residual_df + 2.0)
        slope_se = math.sqrt(residual_var_post / float(np.sum((x_dates - np.mean(x_dates)) ** 2)))
    else:
        slope, slope_se = 0.0, 0.12
    f_base = max(abs(float(np.median(f_array))), _robust_iqr(f_array) / 1.349, 0.05)
    k_n = min(1.0, max(0.4, (n - 2) / 3.0))
    alpha = (slope / f_base) * k_n
    alpha_se = slope_se / f_base * k_n
    sigma_alpha = math.sqrt(1.0 / (1.0 / 0.08 ** 2 + 1.0 / max(alpha_se ** 2, 1e-12)))
    delta_alpha = 1.645 * sigma_alpha
    f_sigma = max(_robust_iqr(f_array) / 1.349, 0.0)
    f_prev_mean = float(np.mean(f_array[:-1])) if n > 1 else float(f_array[-1])
    dt_rest_hours = float(dt_hours_values[-1]) if dt_hours_values else 144.0
    impulse = ((float(f_array[-1]) - f_prev_mean) / max(f_prev_mean, 0.05)) * (dt_rest_hours / 66.0)
    delta_impulse = (
        1.645 * (f_sigma / max(f_prev_mean, 0.05)) *
        math.sqrt(1.0 + 1.0 / max(n - 1, 1)) * (dt_rest_hours / 66.0)
    )
    score_rows = [(i, s) for i, s in enumerate(step_records) if s["gf"] >= 0 and s["ga"] >= 0]
    rho_conv = 0.0
    if score_rows:
        known_f = np.asarray([f_array[i] for i, _ in score_rows], dtype=float)
        goal_diff = np.asarray([s["gf"] - s["ga"] for _, s in score_rows], dtype=float)
        if float(np.std(goal_diff)) < 1e-6:
            mean_diff = float(np.mean(goal_diff))
            rho_raw = 0.50 if mean_diff > 0 else (-0.50 if mean_diff < 0 else 0.0)
        elif float(np.std(known_f)) < 1e-9:
            rho_raw = 0.0
        else:
            rho_raw = float(np.corrcoef(known_f, goal_diff)[0, 1])
        rho_conv = float(np.clip(rho_raw * (len(score_rows) / (len(score_rows) + 2.0)), -1.0, 1.0))
    w_conv = float(np.clip(0.5 + 0.5 * rho_conv, 0.15, 1.0))
    alpha_eff, impulse_eff = alpha * w_conv, impulse * w_conv
    readiness = float(np.clip(1.0 + math.tanh(2.2 * alpha_eff + 1.4 * impulse_eff), 0.80, 1.22))
    physics = {
        "alpha": float(alpha), "delta_alpha": float(delta_alpha),
        "a": float(impulse), "delta_a": float(delta_impulse),
        "rho_conv": float(rho_conv), "w_conv": w_conv,
        "alpha_eff": float(alpha_eff), "a_eff": float(impulse_eff),
        "G": readiness, "F_sigma": float(f_sigma),
        "D_mean": float(np.mean([s["D_t"] for s in step_records])),
        "H_mean": float(np.mean([s["H_t"] for s in step_records])),
        "C_mean": float(np.mean([s["C_t"] for s in step_records])),
    }

    w_steps = np.linspace(0.65, 1.35, n)
    w_steps = w_steps / np.sum(w_steps)

    eff_xt_w = float(sum(wk * s["eff_xt"] for wk, s in zip(w_steps, step_records)))
    az_w = float(sum(wk * s["raw"].get("att_zone_pct", 20.0) for wk, s in zip(w_steps, step_records)))
    bx_w = float(sum(wk * s["raw"].get("box_pct", 5.0) for wk, s in zip(w_steps, step_records)))
    ln_w = float(sum(wk * s["raw"].get("avg_x", 52.5) for wk, s in zip(w_steps, step_records)))
    poss_w = float(sum(wk * s["raw"].get("poss", 50.0) for wk, s in zip(w_steps, step_records)))
    passes_w = float(sum(wk * s["raw"].get("passes", 360.0) for wk, s in zip(w_steps, step_records)))
    ster_w = float(sum(wk * s["sterility"] for wk, s in zip(w_steps, step_records)))

    # 1. КОГЕРЕНТНОСТЬ СТАРТОВЫХ СОСТАВОВ ИЗ 5 CSV (индекс Жаккара C_squad)
    jacc_vals = []
    for i in range(1, n):
        if len(squads[i]) >= 4 and len(squads[i - 1]) >= 4:
            inter = len(squads[i] & squads[i - 1])
            union = len(squads[i] | squads[i - 1])
            if union > 0:
                jacc_vals.append(inter / float(union))
    has_squad_data = (len(jacc_vals) > 0)
    squad_coherence = round(float(np.mean(jacc_vals)), 3) if has_squad_data else 0.0


    is_rotated_last = False
    valid_sq = [sq for sq in squads if len(sq) >= 4]
    if len(valid_sq) >= 3 and len(squads[-1]) >= 4:
        freq = {}
        for sq in valid_sq[:-1]:
            for pl in sq:
                freq[pl] = freq.get(pl, 0) + 1
        core_players = {pl for pl, cnt in freq.items() if cnt >= 2}
        if len(core_players) >= 6:
            overlap_last = len(squads[-1] & core_players) / float(len(core_players))
            is_rotated_last = (0.55 > overlap_last)

    # 2. СИММЕТРИЧНЫЙ БАЛАНС АТАКИ И ЦЕНЫ ПРОПУЩЕННЫХ ГОЛОВ (xt_bal)
    wins = sum(1 for s in step_records if s["gf"] >= 0 and s["gf"] > s["ga"])
    losses = sum(1 for s in step_records if s["gf"] >= 0 and s["ga"] > s["gf"])

    leak_num, gf_num, w_known = 0.0, 0.0, 0.0
    for wk, s in zip(w_steps, step_records):
        if s["gf"] >= 0 and s["ga"] >= 0:
            leak_num += wk * s["ga"]
            gf_num += wk * s["gf"]
            w_known += wk

    leak_w = (leak_num / w_known) if w_known > 0 else 1.15
    gf_w = (gf_num / w_known) if w_known > 0 else 1.25
    gd_w = gf_w - leak_w

    xt_bal = round(eff_xt_w * float(np.exp(-0.22 * max(0.0, leak_w - 0.80))), 2)

    conv_ratio = (gf_w / max(eff_xt_w * 0.42, 0.35)) if w_known > 0 else 1.0
    conv_bonus = float(np.clip((conv_ratio - 1.0) * 4.5, -3.5, 5.5)) if w_known > 0 else 0.0
    squad_term = ((squad_coherence - 0.62) * 16.0) if has_squad_data else 0.0

    ctrl_index = (
        (poss_w - 50.0) * 0.55 +
        (passes_w - 380.0) * 0.030 +
        (ln_w - 51.0) * 0.95 +
        squad_term
    )
    results_index = (gd_w * 4.20 + (wins - losses) * 1.65 + conv_bonus) if w_known > 0 else 0.0
    class_balance = ctrl_index + results_index

    # 3. НАПРАВЛЕННЫЙ НЕЛИНЕЙНЫЙ ШУМ
    med_xt = float(np.median([s["eff_xt"] for s in step_records]))
    med_bx = float(np.median([s["raw"].get("box_pct", 5.0) for s in step_records]))
    late_xt = float(np.mean([s["eff_xt"] for s in step_records[-2:]]))
    late_bx = float(np.mean([s["raw"].get("box_pct", 5.0) for s in step_records[-2:]]))

    h_early = float(np.mean([s["entropy"] for s in step_records[:-2]])) if n >= 3 else step_records[0]["entropy"]
    h_late = float(np.mean([s["entropy"] for s in step_records[-2:]]))
    h_delta = h_late - h_early

    tau_med = float(np.median([s["tau"] for s in step_records]))
    tau_late = float(np.mean([s["tau"] for s in step_records[-2:]]))
    tau_shift = (tau_late - tau_med) / max(tau_med, 0.1)

    spread_late = float(np.mean([s["spread"] for s in step_records[-2:]]))
    is_split = (spread_late > 46.5)

    is_panic = (h_delta > 0.018 and 2.75 > eff_xt_w) or (h_late > 0.850 and 4.20 > bx_w)
    is_auto = (0.018 >= h_delta and xt_bal >= 2.65 and bx_w >= 3.80)
    is_fearful = (tau_shift >= 0.20)
    is_bold = (-0.15 >= tau_shift and xt_bal >= 2.65)

    xi_plus = 0.0
    if late_xt > med_xt * 1.12 and late_bx >= med_bx:
        xi_plus += 2.8
    if is_bold:
        xi_plus += 2.0

    xi_minus = 0.0
    if is_panic:
        xi_minus += 4.2
    if is_fearful:
        xi_minus += 2.0
    if is_split:
        xi_minus += 2.2
    if losses >= 2 and any(s["ga"] > s["gf"] and s["xt"] > 3.1 for s in step_records[-2:]):
        xi_minus += 2.5

    recent_g = [s for s in step_records[-3:] if s["gf"] >= 0]
    luck_delta = float(sum(s["gf"] - 0.42 * s["eff_xt"] for s in recent_g)) if recent_g else 0.0
    last_s = step_records[-1]
    last_gap = (last_s["dt"] - step_records[-2]["dt"]).days if n >= 2 and last_s["dt"] != pd.Timestamp.min and step_records[-2]["dt"] != pd.Timestamp.min else 7

    is_spring = (-1.0 >= luck_delta and xt_bal >= 2.65 and 1 >= losses)
    is_overheated = (luck_delta >= 1.5 and 2.75 > xt_bal and 0.3 >= gd_w)
    is_hangover = (last_s["gf"] >= 0 and last_s["ga"] >= 0 and (last_s["gf"] - last_s["ga"]) >= 3 and 4 >= last_gap and 0.5 >= gd_w)

    e_drain = ((passes_w / 420.0) + (az_w / 24.0)) * (6.0 / max(avg_rest_days, 2.5))
    fatigue_pen = 1.8 if (e_drain >= 2.10 and not is_rotated_last) else 0.0

    recent_wins = sum(1 for s in step_records[-2:] if s["gf"] >= 0 and s["gf"] > s["ga"])
    high_line_vuln = (
        ln_w >= w["trap_line"] and
        not is_auto and
        recent_wins == 0 and
        (is_panic or is_split or ster_w >= 16.0)
    )

    emo_shift = 3.2 if is_spring else (-2.8 if is_overheated else (-2.0 if is_hangover else 0.0))
    total_power = (
        class_balance +
        az_w * 0.45 +
        bx_w * 1.45 +
        xt_bal * 2.50 -
        max(0.0, ster_w - 15.5) * 0.30 +
        (2.5 if is_auto else 0.0) +
        xi_plus -
        xi_minus +
        emo_shift -
        fatigue_pen
    )


    graph_info = _build_squad_interaction_graph(step_records)
    feature_pack = _select_main_feature_and_human_factor(
        step_records, w_steps, graph_info, spread_late, eff_xt_w, upcoming_match_date
    )
    avg_grid = sum(wk * s["zone_grid"] for wk, s in zip(w_steps, step_records))

    return {
        "team": seq[0]["team"],
        "n": n,
        "dates": " -> ".join(m["date"] for m in seq),
        "rest_days": avg_rest_days,
        "fatigued": (fatigue_pen > 0),
        "steps": step_records,
        "power": round(float(total_power), 2),
        "ctrl_index": round(float(ctrl_index), 2),
        "eff_xt_w": round(float(eff_xt_w), 2),
        "xt_bal": xt_bal,
        "leak_w": round(float(leak_w), 2),
        "gf_w": round(float(gf_w), 2),
        "poss_w": round(float(poss_w), 1),
        "passes_w": round(float(passes_w), 0),
        "bx_w": round(float(bx_w), 1),
        "ln_w": round(float(ln_w), 1),
        "squad_coh": squad_coherence,
        "is_spring": is_spring,
        "is_panic": is_panic,
        "is_split": is_split,
        "high_line_vuln": high_line_vuln,
        "feature_pack": feature_pack,
        "avg_grid": avg_grid,
        "physics": physics,
    }

def _gamma_status_text(gamma):
    if gamma > 0.15:
        return "усиливается к 5-му туру"
    if -0.15 > gamma:
        return "угасает к 5-му туру"
    return "стабилен на отрезке 5 игр"

def _compute_mirror_flank_breach(prof_atk, prof_def):
    """Зеркальное наложение карт 6x4: пробивает ли ударный фланг атакующей команды слабую бровку обороны."""
    grid_a = prof_atk.get("avg_grid")
    grid_d = prof_def.get("avg_grid")
    if grid_a is None or grid_d is None:
        return 0.0, ""
    grid_d_mir = grid_d[::-1, ::-1]
    atk_left = float(np.sum(grid_a[4:, 0]))
    atk_right = float(np.sum(grid_a[4:, 3]))
    def_on_left = float(np.sum(grid_d_mir[4:, 0]))
    def_on_right = float(np.sum(grid_d_mir[4:, 3]))

    left_gap = max(0.0, atk_left - def_on_left)
    right_gap = max(0.0, atk_right - def_on_right)
    if left_gap >= right_gap and left_gap > 0.018:
        return round(min(left_gap * 45.0, 2.8), 2), "левый фланг атаки против ослабленной правой бровки соперника"
    if right_gap > left_gap and right_gap > 0.018:
        return round(min(right_gap * 45.0, 2.8), 2), "правый фланг атаки против ослабленной левой бровки соперника"
    return 0.0, ""

def _compute_style_clash_bonus(prof_a, prof_b, w_mult, heavy_weather=False):
    """Нелинейное зацепление 'Фишка А x Фишка Б' (камень - ножницы - бумага) и зеркальный пробой зон."""
    fa = prof_a["feature_pack"]
    fb = prof_b["feature_pack"]
    ra, rb = fa["r_star"], fb["r_star"]
    ga, gb = fa["gamma"], fb["gamma"]

    f_a = fa["f_final"]
    f_b = fb["f_final"]
    attack_mult_a = 1.0
    attack_mult_b = 1.0
    if heavy_weather:
        if ra == "M2":
            attack_mult_a *= 0.80
        if rb == "M2":
            attack_mult_b *= 0.80
    if ra == "M5" and (not fa["bridge_alive"] or ga < -0.05):
        attack_mult_a *= 0.80
    if rb == "M5" and (not fb["bridge_alive"] or gb < -0.05):
        attack_mult_b *= 0.80
    f_a *= attack_mult_a
    f_b *= attack_mult_b
    late_gd_a = sum(
        step["gf"] - step["ga"]
        for step in prof_a.get("steps", [])[-2:]
        if step.get("gf", -1) >= 0 and step.get("ga", -1) >= 0
    )
    late_gd_b = sum(
        step["gf"] - step["ga"]
        for step in prof_b.get("steps", [])[-2:]
        if step.get("gf", -1) >= 0 and step.get("ga", -1) >= 0
    )
    momentum_shift = float(np.clip(
        (late_gd_a - late_gd_b) * 0.42 + (ga - gb) * 2.4,
        -2.6,
        2.6,
    ))

    if 1.0 > w_mult:
        pen_w = 1.0 - w_mult
        if ra == "M2":
            f_a *= (1.0 - 0.85 * pen_w)
        if rb == "M2":
            f_b *= (1.0 - 0.85 * pen_w)

    clash_a = 0.0
    clash_b = 0.0
    clash_reasons_a = []
    clash_reasons_b = []

    if ra == "M1" and rb == "M2" and (-0.08 > gb or not fb["bridge_alive"] or prof_b["high_line_vuln"]):
        clash_a += 2.6
        clash_reasons_a.append("ловит на быстрых контратаках высокую линию соперника, у которого сбоит контроль мяча")
    if rb == "M1" and ra == "M2" and (-0.08 > ga or not fa["bridge_alive"] or prof_a["high_line_vuln"]):
        clash_b += 2.6
        clash_reasons_b.append("ловит на быстрых контратаках высокую линию соперника, у которого сбоит контроль мяча")

    if ra == "M2" and rb == "M4" and ga > 0.05 and fa["bridge_alive"] and (-0.05 > gb or not fb["bridge_alive"]):
        clash_a += 2.1
        clash_reasons_a.append("методично расшатывает низкий блок соперника, потерявшего компактность")
    if rb == "M2" and ra == "M4" and gb > 0.05 and fb["bridge_alive"] and (-0.05 > ga or not fa["bridge_alive"]):
        clash_b += 2.1
        clash_reasons_b.append("методично расшатывает низкий блок соперника, потерявшего компактность")

    if ra == "M4" and rb == "M5" and fa["bridge_alive"] and (not fb["bridge_alive"] or 0.0 > gb):
        clash_a += 2.0
        clash_reasons_a.append("гасит индивидуальные атаки соперника за счёт компактного оборонительного блока")
    if rb == "M4" and ra == "M5" and fb["bridge_alive"] and (not fa["bridge_alive"] or 0.0 > ga):
        clash_b += 2.0
        clash_reasons_b.append("гасит индивидуальные атаки соперника за счёт компактного оборонительного блока")

    breach_a, note_a = _compute_mirror_flank_breach(prof_a, prof_b)
    breach_b, note_b = _compute_mirror_flank_breach(prof_b, prof_a)
    if breach_a > 0.6 and (ra == "M3" or breach_a > breach_b + 0.4):
        clash_a += breach_a * (1.25 if ra == "M3" else 0.75)
        if note_a:
            clash_reasons_a.append(f"продавливает {note_a}")
    if breach_b > 0.6 and (rb == "M3" or breach_b > breach_a + 0.4):
        clash_b += breach_b * (1.25 if rb == "M3" else 0.75)
        if note_b:
            clash_reasons_b.append(f"продавливает {note_b}")

    feat_diff = (f_a - f_b) * 5.2 + (clash_a - clash_b) + momentum_shift
    return {
        "feat_diff": round(float(feat_diff), 2),
        "f_a": round(f_a, 3),
        "f_b": round(f_b, 3),
        "clash_a": round(float(clash_a), 3),
        "clash_b": round(float(clash_b), 3),
        "attack_mult_a": round(float(attack_mult_a), 3),
        "attack_mult_b": round(float(attack_mult_b), 3),
        "reasons_a": clash_reasons_a,
        "reasons_b": clash_reasons_b,
    }

def _build_human_summary(fav, und, pf, pu, mode, clash_info, is_fav_a, weather_note="", model_info=None):
    """Структурированный вердикт по серии и физическому вектору без упоминания игроков."""
    model_info = model_info or {}

    def series_description(profile):
        physics = profile["physics"]
        alpha, delta = physics["alpha"], physics["delta_alpha"]
        f_values = [step["F_t"] for step in profile["steps"]]
        irregular = _robust_iqr(f_values) / max(abs(float(np.median(f_values))), 0.05) > 0.35
        if alpha > delta:
            rhythm = "набирает ход"
        elif alpha < -delta:
            rhythm = "сбавляет темп"
        elif irregular:
            rhythm = "рваный ритм против разных соперников"
        else:
            rhythm = "ровно держит рисунок"
        return f"{profile['n']} игр: {rhythm} (α={alpha:+.3f}, коридор ±δ_α={delta:.3f})"

    def physical_description(profile):
        physics = profile["physics"]
        alpha_signal = "выше шума" if abs(physics["alpha"]) > physics["delta_alpha"] else "в пределах шума"
        impulse_signal = "выше шума" if abs(physics["a"]) > physics["delta_a"] else "в пределах шума"
        rho = physics["rho_conv"]
        if rho >= 0.15:
            conversion = "подъём подтверждается очками и счётом"
        elif rho <= -0.15:
            conversion = "холостой разгон без конверсии в голы"
        else:
            conversion = "связь физики со счётом пока неубедительна"
        return (
            f"{profile['team']}: α={physics['alpha']:+.3f} против ±δ_α={physics['delta_alpha']:.3f} ({alpha_signal}); "
            f"a={physics['a']:+.3f} против ±δ_a={physics['delta_a']:.3f} ({impulse_signal}); "
            f"ρ_conv={rho:+.3f} — {conversion}"
        )

    d_f, d_u = pf["physics"]["D_mean"], pu["physics"]["D_mean"]
    delta_d = float(model_info.get("delta_D", 0.0))
    if abs(d_f - d_u) <= delta_d:
        geometry = f"компактность статистически равна (D_t {d_f:.1f} м против {d_u:.1f} м, коридор ±δ_D={delta_d:.1f} м)"
    elif d_f < d_u:
        geometry = f"блок плотнее у {fav} (D_t {d_f:.1f} м против {d_u:.1f} м, коридор ±δ_D={delta_d:.1f} м)"
    else:
        geometry = f"блок плотнее у {und} (D_t {d_u:.1f} м против {d_f:.1f} м, коридор ±δ_D={delta_d:.1f} м)"
    delta_h = float(model_info.get("delta_H", 0.0))
    geometry += (
        f"; интенсивность H_t {pf['physics']['H_mean']:+.2f} против {pu['physics']['H_mean']:+.2f} "
        f"(коридор ±δ_H={delta_h:.2f})"
    )

    parts = [
        f"{'Ожидается НИЧЬЯ (Х).' if mode == 'draw' else f'Фаворит — {fav}, аутсайдер — {und}.'}",
        f"Тактика и динамика: {fav} {series_description(pf)}; {und} {series_description(pu)}.",
        f"Вектор физики 11 игроков: {physical_description(pf)}; {physical_description(pu)}.",
        f"Геометрия трёх линий: {geometry}.",
    ]
    if mode == "draw":
        la = float(model_info.get("lambda_fav", 0.0))
        lb = float(model_info.get("lambda_und", 0.0))
        delta_l = float(model_info.get("delta_lambda", 0.0))
        draw_kind = model_info.get("draw_type", "средняя ничья")
        parts.append(
            f"Ожидаемые голы: λ={la:.2f} против λ={lb:.2f}; |Δλ|={abs(la - lb):.2f} "
            f"при коридоре ±δ_λ={delta_l:.2f} — {draw_kind}."
        )
    if weather_note:
        if float(model_info.get("w_mult", 1.0)) <= 0.80:
            parts.append(f"Погодный фактор активен и нивелирует разницу: {weather_note}.")
        else:
            parts.append(f"Погодный фактор: {weather_note}.")
    return " ".join(parts)

def evaluate_positional_matrix(prof_a, prof_b, w, city_name="", match_date="", up_ctx=None):
    """Нелинейное зацепление серий команд: 5 фишек + граф игроков + зеркальные зоны 6x4 + Open-Meteo."""
    steps_a, steps_b = prof_a["steps"], prof_b["steps"]
    k_len = min(len(steps_a), len(steps_b))
    sub_a, sub_b = steps_a[-k_len:], steps_b[-k_len:]

    w_steps = np.linspace(0.65, 1.35, k_len)
    w_steps = w_steps / np.sum(w_steps)

    ch_a = sum(1 for s in sub_a if s["is_chirva"])
    ch_b = sum(1 for s in sub_b if s["is_chirva"])
    step_lines = []

    for k in range(k_len):
        sa, sb = sub_a[k], sub_b[k]
        sim_ab, _, _ = compute_similarity_details(sa["sig"], sb["sig"])
        sc_str_a = f" ({sa['gf']}:{sa['ga']})" if sa["gf"] >= 0 else ""
        sc_str_b = f" ({sb['gf']}:{sb['ga']})" if sb["gf"] >= 0 else ""
        step_lines.append(
            f"Игра {k+1} ({sa['date']}{sc_str_a} против {sb['date']}{sc_str_b}): "
            f"{prof_a['team']} угроза {sa['eff_xt']} | {prof_b['team']} угроза {sb['eff_xt']} | Сходство стиля {sim_ab:.0f}%"
        )

    ta, tb = prof_a["team"], prof_b["team"]
    effs_a = [s["score"] for s in sub_a]
    effs_b = [s["score"] for s in sub_b]
    tr_a = round(float(np.mean(effs_a[-2:]) - np.mean(effs_a[:-2])), 1) if k_len >= 3 else 0.0
    tr_b = round(float(np.mean(effs_b[-2:]) - np.mean(effs_b[:-2])), 1) if k_len >= 3 else 0.0

    wa = lambda arr, key, d: round(float(sum(wk * s["raw"].get(key, d) for wk, s in zip(w_steps, arr))), 1)
    az_a, az_b = wa(sub_a, "att_zone_pct", 20.0), wa(sub_b, "att_zone_pct", 20.0)
    bx_a, bx_b = wa(sub_a, "box_pct", 5.0), wa(sub_b, "box_pct", 5.0)
    ln_a, ln_b = wa(sub_a, "avg_x", 52.5), wa(sub_b, "avg_x", 52.5)
    xt_a, xt_b = prof_a["xt_bal"], prof_b["xt_bal"]

    if xt_a >= 3.3 and xt_b >= 3.3 and bx_a >= 5.5 and bx_b >= 5.5:
        tot_h = "ТБ 2.5"
    elif (2.2 >= xt_a and 3.2 >= bx_a) or (2.2 >= xt_b and 3.2 >= bx_b):
        tot_h = "ТМ 2.5"
    else:
        tot_h = "Тотал 2–3"

    up_ctx = up_ctx or {}
    upcoming_match_date = (
        up_ctx.get("match_date") or match_date or up_ctx.get("date") or ""
    )
    rest_days_a = _calendar_days_between(
        steps_a[-1].get("date", "") if steps_a else "",
        upcoming_match_date,
    )
    rest_days_b = _calendar_days_between(
        steps_b[-1].get("date", "") if steps_b else "",
        upcoming_match_date,
    )
    dense_a = rest_days_a is not None and 0 <= rest_days_a <= 4
    dense_b = rest_days_b is not None and 0 <= rest_days_b <= 4
    eta_a = float(prof_a["feature_pack"]["eta_human"])
    eta_b = float(prof_b["feature_pack"]["eta_human"])
    if dense_a and not prof_a["feature_pack"].get("calendar_eta_adjusted", False) and eta_a < 1.0:
        eta_a = 1.0 - 0.5 * (1.0 - eta_a)
    if dense_b and not prof_b["feature_pack"].get("calendar_eta_adjusted", False) and eta_b < 1.0:
        eta_b = 1.0 - 0.5 * (1.0 - eta_b)

    if up_ctx.get("weather_factor") is not None and str(up_ctx.get("city", "")).strip().lower() == city_name.strip().lower():
        w_mult = float(up_ctx.get("weather_factor", 1.0))
        weather_note = str(up_ctx.get("weather_note", ""))
    else:
        w_mult, weather_note = _fetch_open_meteo_factor(city_name, match_date)

    weather_key = f"{city_name.lower()}_{str(match_date).strip()}"
    if up_ctx.get("weather_factor") is not None and str(up_ctx.get("city", "")).strip().lower() == city_name.strip().lower():
        rain_mm = float(up_ctx.get("rain_mm", up_ctx.get("precip_mm", 0.0)) or 0.0)
        wind_kmh = float(up_ctx.get("wind_kmh", 0.0) or 0.0)
    else:
        rain_mm, wind_kmh = _WEATHER_CONDITIONS_CACHE.get(weather_key, (0.0, 0.0))
    heavy_weather = rain_mm >= 8.0 or wind_kmh >= 45.0

    clash_info = _compute_style_clash_bonus(prof_a, prof_b, w_mult, heavy_weather)
    atk_a = max(0.0, float(prof_a.get("eff_xt_w", prof_a.get("xt_bal", 0.0)))) * (
        1.0 + 0.22 * float(prof_a["feature_pack"]["gamma"])
    )
    atk_b = max(0.0, float(prof_b.get("eff_xt_w", prof_b.get("xt_bal", 0.0)))) * (
        1.0 + 0.22 * float(prof_b["feature_pack"]["gamma"])
    )
    home_advantage = (
        0.10
        if any(s["gf"] >= 0 and s["gf"] > s["ga"] for s in steps_a[-2:])
        else 0.0
    )
    lambda_a = (
        (0.50 + 0.46 * atk_a) *
        eta_a *
        clash_info["attack_mult_a"] +
        0.30 * (float(prof_b.get("leak_w", 1.15)) - 1.0) +
        0.07 * (clash_info["clash_a"] - clash_info["clash_b"]) +
        home_advantage
    )
    lambda_b = (
        (0.50 + 0.46 * atk_b) *
        eta_b *
        clash_info["attack_mult_b"] +
        0.30 * (float(prof_a.get("leak_w", 1.15)) - 1.0) +
        0.07 * (clash_info["clash_b"] - clash_info["clash_a"])
    )
    theta_att = float(w.get("theta_att", 0.45))
    theta_def = float(w.get("theta_def", 0.35))
    readiness_a = float(prof_a.get("physics", {}).get("G", 1.0))
    readiness_b = float(prof_b.get("physics", {}).get("G", 1.0))
    lambda_a *= readiness_a ** theta_att * readiness_b ** (-theta_def)
    lambda_b *= readiness_b ** theta_att * readiness_a ** (-theta_def)
    if heavy_weather:
        if not prof_a["feature_pack"]["bridge_alive"]:
            lambda_b += 0.15
        if not prof_b["feature_pack"]["bridge_alive"]:
            lambda_a += 0.15
    if dense_a and dense_b:
        lambda_a *= 0.92
        lambda_b *= 0.92
    lambda_a = float(np.clip(lambda_a, 0.35, 3.20))
    lambda_b = float(np.clip(lambda_b, 0.35, 3.20))

    def expected_goals(profile):
        known = [s["gf"] for s in profile["steps"] if s["gf"] >= 0 and s["ga"] >= 0]
        return len(known), float(sum(known))

    n_a, sum_gf_a = expected_goals(prof_a)
    n_b, sum_gf_b = expected_goals(prof_b)
    n0_lambda, mu0_lambda = 3.0, 1.35
    var_a = (n0_lambda * mu0_lambda + sum_gf_a) / ((n0_lambda + n_a) ** 2)
    var_b = (n0_lambda * mu0_lambda + sum_gf_b) / ((n0_lambda + n_b) ** 2)
    delta_lambda = float(np.clip(1.28 * math.sqrt(var_a + var_b), 0.22, 0.42))

    def robust_standard_error(profile, field):
        vals = [float(s.get(field, 0.0)) for s in profile["steps"]]
        n_vals = max(len(vals), 1)
        scale = _robust_iqr(vals) / 1.349
        return scale / math.sqrt(n_vals)

    delta_d = 1.645 * math.sqrt(
        robust_standard_error(prof_a, "D_t") ** 2 + robust_standard_error(prof_b, "D_t") ** 2
    )
    delta_h = 1.645 * math.sqrt(
        robust_standard_error(prof_a, "H_t") ** 2 + robust_standard_error(prof_b, "H_t") ** 2
    )
    delta_d = max(delta_d, 0.1)
    delta_h = max(delta_h, 0.01)

    poisson_a = [
        (lambda_a ** goals) * math.exp(-lambda_a) / math.factorial(goals)
        for goals in range(7)
    ]
    poisson_b = [
        (lambda_b ** goals) * math.exp(-lambda_b) / math.factorial(goals)
        for goals in range(7)
    ]
    p1 = sum(poisson_a[i] * poisson_b[j] for i in range(7) for j in range(7) if i > j)
    px = sum(poisson_a[i] * poisson_b[i] for i in range(7))
    p2 = sum(poisson_a[i] * poisson_b[j] for i in range(7) for j in range(7) if i < j)
    probability_mass = p1 + px + p2
    p1 /= probability_mass
    px /= probability_mass
    p2 /= probability_mass
    pi0 = float(np.clip(w.get("pi0", 0.05), 0.0, 0.50))
    p_infl_draw = pi0 + (1.0 - pi0) * px
    p_infl_1 = (1.0 - pi0) * p1
    p_infl_2 = (1.0 - pi0) * p2
    net = round(lambda_a - lambda_b, 2)

    draw_kind = (
        "низовая ничья (0:0 / 1:1)" if lambda_a + lambda_b < 2.15 else
        ("средняя ничья (1:1 / 2:2)" if lambda_a + lambda_b < 2.85 else "результативная ничья (2:2 / 3:3)")
    )
    force_draw = (
        (abs(lambda_a - lambda_b) <= delta_lambda and p_infl_draw >= 0.78 * max(p_infl_1, p_infl_2)) or
        p_infl_draw >= max(p_infl_1, p_infl_2) or
        (abs(lambda_a - lambda_b) <= 0.65 and w_mult <= 0.80)
    )
    lambda_by_team = {ta: lambda_a, tb: lambda_b}

    def und_team(team):
        return tb if team == ta else ta

    def model_summary(favored_team):
        other_team = und_team(favored_team)
        return {
            "lambda_fav": lambda_by_team[favored_team],
            "lambda_und": lambda_by_team[other_team],
            "delta_lambda": delta_lambda,
            "delta_D": delta_d,
            "delta_H": delta_h,
            "draw_type": draw_kind,
            "w_mult": w_mult,
        }

    if force_draw:
        sig = f"НИЧЬЯ (Х) — равное противостояние | {tot_h}"
        cmt = _build_human_summary(ta, tb, prof_a, prof_b, "draw", clash_info, True, weather_note, model_summary(ta))
    elif p1 > p2:
        outcome = "П1" if p1 > 0.52 else "1Х"
        sig = f"Фаворит: {ta} ({outcome}; P={p1:.1%}) | {tot_h}"
        cmt = _build_human_summary(ta, tb, prof_a, prof_b, "fav", clash_info, True, weather_note, model_summary(ta))
    else:
        outcome = "П2" if p2 > 0.52 else "Х2"
        sig = f"Фаворит: {tb} ({outcome}; P={p2:.1%}) | {tot_h}"
        cmt = _build_human_summary(tb, ta, prof_b, prof_a, "fav", clash_info, False, weather_note, model_summary(tb))

    return {
        "diff": net,
        "sig": sig,
        "comment": cmt,
        "probabilities": {"П1": p_infl_1, "Х": p_infl_draw, "П2": p_infl_2},
        "lambda_a": lambda_a,
        "lambda_b": lambda_b,
        "delta_lambda": delta_lambda,
        "delta_D": delta_d,
        "delta_H": delta_h,
        "pi0": pi0,
        "steps_detail": " || ".join(step_lines),
        "az_a": az_a, "az_b": az_b, "bx_a": bx_a, "bx_b": bx_b,
        "xt_a": xt_a, "xt_b": xt_b, "ln_a": ln_a, "ln_b": ln_b,
        "tr_a": f"{tr_a:+.1f}", "tr_b": f"{tr_b:+.1f}",
        "stab_a": f"{ch_a}/{k_len}", "stab_b": f"{ch_b}/{k_len}",
    }


def run_local_autonomous_matchup(matches_list, upcoming_match=None, city_name="", match_date="", progress_cb=None):
    """Автономный полный расчёт на ПК в 1 клик (Локальный кэш / API -> Нелинейная модель -> БД)."""
    from api_fetcher import fetch_all_matches_for_gui

    loaded_dfs, up_ctx, fetch_logs = fetch_all_matches_for_gui(
        matches_list, upcoming_match=upcoming_match, progress_cb=progress_cb
    )

    items_a, items_b = [], []
    for m in matches_list:
        key = f"{m['slot_id']}_{m['match_idx']}"
        df_m = loaded_dfs.get(key)
        if df_m is None or len(df_m) < 10:
            continue

        raw_s = str(m.get("date", "")).strip()
        fixed_s = re.sub(r"^(\d{2})\.(\d{2})0?(20\d{2})$", r"\1.\2.\3", raw_s)
        digits = re.sub(r"\D", "", fixed_s)
        if len(digits) == 8:
            dt_s = f"{digits[:2]}.{digits[2:4]}.{digits[4:8]}"
        elif len(digits) == 9 and digits[4] == "0":
            dt_s = f"{digits[:2]}.{digits[2:4]}.{digits[5:9]}"
        else:
            dt_s = fixed_s
        try:
            dt_obj = pd.to_datetime(dt_s, dayfirst=True)
        except Exception:
            dt_obj = pd.Timestamp.min

        raw_sig = build_match_signature(df_m)
        rec = {
            "dt": dt_obj,
            "date": dt_s,
            "team": str(m.get("team", "")).strip(),
            "df": df_m,
            "sig": raw_sig,
        }
        if m.get("slot_id") == "main":
            items_a.append(rec)
        else:
            items_b.append(rec)

    if len(items_a) < 3 or len(items_b) < 3:
        raise ValueError(
            "Недостаточно загруженных матчей для расчёта (нужно минимум по 3 игры).\n"
            + "\n".join(fetch_logs)
        )

    db_path = get_learning_db_path()
    hist_df = (
        pd.read_csv(db_path, sep=";", encoding="utf-8-sig", dtype=str, keep_default_na=False)
        if os.path.exists(db_path)
        else pd.DataFrame()
    )
    if not hist_df.empty:
        hist_df = hist_df.fillna("").replace({"nan": "", "NaN": ""})

    w, _ = summarize_accuracy(hist_df)

    eff_city = str(up_ctx.get("city") or city_name or "").strip()
    eff_date = str(match_date or up_ctx.get("match_date") or up_ctx.get("date") or "").strip()

    pa = analyze_team_steps(items_a, w, upcoming_match_date=eff_date)
    pb = analyze_team_steps(items_b, w, upcoming_match_date=eff_date)
    res = evaluate_positional_matrix(pa, pb, w, city_name=eff_city, match_date=eff_date, up_ctx=up_ctx)

    row_dict = {
        "Дата": "",
        "Команда А": pa["team"],
        "Команда Б": pb["team"],
        "Факт счёт": "",
        "Проверка": "⏳ Ждёт дату и счёт",
        "Индекс А vs Б": f"{res['diff']:+.2f}",
        "Сигнал модели (5 игр + Б.Г. Чирва)": res["sig"],
        "Итоговый комментарий": res["comment"],
        "Пошаговый разбор": res["steps_detail"],
        "Игр в серии": f"{pa['n']} vs {pb['n']}",
        "А: Серия (снизу вверх)": pa["dates"],
        "Б: Серия (снизу вверх)": pb["dates"],
        "А: xT": res["xt_a"],
        "Б: xT": res["xt_b"],
        "А: Стаб %": res["stab_a"],
        "Б: Стаб %": res["stab_b"],
        "А: Тренд посл.": res["tr_a"],
        "Б: Тренд посл.": res["tr_b"],
        "А: ЗА<=35м %": res["az_a"],
        "Б: ЗА<=35м %": res["az_b"],
        "А: Штрафная %": res["bx_a"],
        "Б: Штрафная %": res["bx_b"],
        "А: Линия (свеж.)": f"{res['ln_a']}м",
        "Б: Линия (свеж.)": f"{res['ln_b']}м",
    }

    target_idx = None
    if not hist_df.empty and "Команда А" in hist_df.columns and "Команда Б" in hist_df.columns:
        dup_mask = (
            (hist_df["Команда А"].astype(str).str.strip() == pa["team"]) &
            (hist_df["Команда Б"].astype(str).str.strip() == pb["team"]) &
            (hist_df["Факт счёт"].astype(str).str.strip() == "")
        )
        if dup_mask.any():
            target_idx = int(hist_df[dup_mask].index[-1])

    if target_idx is not None:
        for col_k, val_v in row_dict.items():
            hist_df.at[target_idx, col_k] = str(val_v)
    else:
        str_row = {k: str(v) for k, v in row_dict.items()}
        hist_df = pd.concat([hist_df, pd.DataFrame([str_row])], ignore_index=True).fillna("")

    hist_df.to_csv(db_path, index=False, sep=";", encoding="utf-8-sig")

    ui_summary = {
        "Команда А": pa["team"],
        "Команда Б": pb["team"],
        "Перевес А-Б": f"{res['diff']:+.2f}",
        "Рекомендация модели": res["sig"],
        "Комментарий (почему так)": res["comment"],
        "up_ctx": up_ctx,
        "loaded_dfs": loaded_dfs,
    }
    return ui_summary, hist_df, fetch_logs

def _evaluate_row_check(r):
    s_i = str(r.get("Факт счёт", "")).strip()
    d_i = str(r.get("Дата", "")).strip()
    sig_i = str(r.get("Сигнал модели (5 игр + Б.Г. Чирва)", ""))
    if not (d_i and re.fullmatch(r"\d+:\d+", s_i)):
        return "⏳ Ждёт дату и счёт"
    ga, gb = [int(x) for x in s_i.split(":")]
    low_sig = sig_i.lower()
    if "пропуск" in low_sig or "равны" in low_sig:
        return "⏭ Отфильтрован"
    if "НИЧЬЯ (Х)" in sig_i or "НИЧЬИ (Х)" in sig_i:
        return "✅ Совпал (Ничья Х)" if ga == gb else "❌ Не совпал"
    ta = str(r.get("Команда А", "")).strip()
    tb = str(r.get("Команда Б", "")).strip()
    if (ta and ta in sig_i and ga >= gb) or (tb and tb in sig_i and gb >= ga):
        return "✅ Совпал (1Х/Х2)"
    return "❌ Не совпал"

def open_self_learning_dialog(app):
    db_path = get_learning_db_path()
    win = tk.Toplevel(app.root)
    win.title("🧠 Прогноз матча (Составы + Баланс xT/обороны + Open-Meteo)")
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry(f"{min(1360, int(sw * 0.96))}x{min(800, int(sh * 0.90))}")
    win.configure(bg="#18191c")

    up_init = getattr(app, "upcoming_context", {}) or {}
    calib_var = tk.StringVar(value="")
    score_var = tk.StringVar(value="")
    mdate_var = tk.StringVar(value=str(up_init.get("date", "")).strip())
    city_var = tk.StringVar(value=str(up_init.get("city", "")).strip())
    raw_df = pd.read_csv(db_path, sep=";", encoding="utf-8-sig", dtype=str, keep_default_na=False) if os.path.exists(db_path) else pd.DataFrame()
    if not raw_df.empty:
        raw_df = raw_df.fillna("").replace({"nan": "", "NaN": ""})
    df_holder = {"df": raw_df}

    top = tk.Frame(win, bg="#202225", padx=12, pady=8)
    top.pack(fill=tk.X)
    tk.Label(top, text="🧠 СИММЕТРИЧНЫЙ АНАЛИЗ СЕРИЙ (3–5 ИГР) И ИТОГОВЫЙ ПРОГНОЗ", bg="#202225", fg="#c084fc", font=("Arial", 10, "bold")).pack(side=tk.LEFT)
    tk.Label(top, textvariable=calib_var, bg="#202225", fg="#3ba55c", font=("Arial", 9, "bold")).pack(side=tk.RIGHT)

    bar = tk.Frame(win, bg="#282b30", padx=12, pady=8)
    bar.pack(fill=tk.X)

    cols = ("dt", "ta", "tb", "sc", "chk", "idx", "sig", "cmt", "da", "db", "xt", "az", "ln")
    tf = tk.Frame(win, bg="#18191c")
    tf.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)
    tree = ttk.Treeview(tf, columns=cols, show="headings", height=17)
    heads = [
        ("dt", "Дата", 80), ("ta", "Команда А", 120), ("tb", "Команда Б", 120), ("sc", "Счёт", 50),
        ("chk", "Проверка", 140), ("idx", "Перевес", 65), ("sig", "Краткий вердикт", 260),
        ("cmt", "Понятный прогноз (строго по реальным разницам показателей)", 400),
        ("da", "Серия А (снизу вверх)", 150), ("db", "Серия Б (снизу вверх)", 150),
        ("xt", "Баланс xT", 105), ("az", "ЗА / Штр %", 105), ("ln", "Линия м", 90),
    ]
    for c, t, w in heads:
        tree.heading(c, text=t)
        tree.column(c, width=w, minwidth=w, stretch=False, anchor="center" if c in ("dt", "sc", "idx", "xt", "az", "ln") else "w")

    ysb = ttk.Scrollbar(tf, orient="vertical", command=tree.yview)
    xsb = ttk.Scrollbar(tf, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
    tree.grid(row=0, column=0, sticky="nsew")
    ysb.grid(row=0, column=1, sticky="ns")
    xsb.grid(row=1, column=0, sticky="ew")
    tf.rowconfigure(0, weight=1)
    tf.columnconfigure(0, weight=1)

    comment_box = tk.Text(win, height=4, bg="#202225", fg="#facc15", font=("Arial", 10, "bold"), wrap=tk.WORD, padx=10, pady=6)
    comment_box.pack(fill=tk.X, padx=10, pady=(0, 8))

    def on_select(event):
        sel = tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if len(df_holder["df"]) > idx:
            r = df_holder["df"].iloc[idx]
            if r.get("Дата", ""):
                mdate_var.set(r.get("Дата", ""))
            score_var.set(r.get("Факт счёт", ""))
            txt = r.get("Итоговый комментарий", "")
            steps_txt = r.get("Пошаговый разбор", "")
            comment_box.delete("1.0", tk.END)
            comment_box.insert("1.0", f"{txt}\n{steps_txt}" if steps_txt else txt)

    tree.bind("<<TreeviewSelect>>", on_select)

    def refresh_view():
        _, info = summarize_accuracy(df_holder["df"])
        calib_var.set(info)
        for it in tree.get_children():
            tree.delete(it)
        df = df_holder["df"]
        if df.empty:
            return
        for idx, r in df.iterrows():
            tree.insert("", tk.END, iid=str(idx), values=(
                r.get("Дата", ""), r.get("Команда А", ""), r.get("Команда Б", ""), r.get("Факт счёт", ""),
                r.get("Проверка", ""), r.get("Индекс А vs Б", ""), r.get("Сигнал модели (5 игр + Б.Г. Чирва)", ""),
                r.get("Итоговый комментарий", ""),
                r.get("А: Серия (снизу вверх)", ""), r.get("Б: Серия (снизу вверх)", ""),
                f"{r.get('А: xT', '')} ({r.get('А: Стаб %', '')}) / {r.get('Б: xT', '')} ({r.get('Б: Стаб %', '')})",
                f"{r.get('А: ЗА<=35м %', '')}/{r.get('А: Штрафная %', '')} vs {r.get('Б: ЗА<=35м %', '')}/{r.get('Б: Штрафная %', '')}",
                f"{r.get('А: Линия (свеж.)', '')} | {r.get('Б: Линия (свеж.)', '')}",
            ))

    def save_db():
        df_holder["df"].to_csv(db_path, index=False, sep=";", encoding="utf-8-sig")
        refresh_view()
    def add_current_from_app():
        try:
            main_blk = getattr(app, "main_block", None)
            cand_blks = getattr(app, "cand_blocks", [])
            cand_blk = cand_blks[0] if cand_blks else None

            up_ctx = getattr(app, "upcoming_context", {}) or {}
            if not city_var.get().strip() and up_ctx.get("city"):
                city_var.set(str(up_ctx.get("city", "")).strip())
            if not mdate_var.get().strip() and (up_ctx.get("match_date") or up_ctx.get("date")):
                mdate_var.set(str(up_ctx.get("match_date") or up_ctx.get("date")).strip())

            slots = {"main": [], "cand_1": []}
            for sid, blk in (("main", main_blk), ("cand_1", cand_blk)):
                if blk is None:
                    continue
                for item in getattr(blk, "matches_data", []):
                    if not isinstance(item, dict):
                        continue
                    df_item = item.get("df")
                    sig_item = item.get("sig")
                    if sig_item is None and df_item is not None and len(df_item) > 0:
                        sig_item = build_match_signature(df_item)

                    if sig_item is None:
                        continue
                    raw_s = str(item.get("date", "")).strip()
                    fixed_s = re.sub(r"^(\d{2})\.(\d{2})0?(20\d{2})$", r"\1.\2.\3", raw_s)
                    digits = re.sub(r"\D", "", fixed_s)
                    if len(digits) == 8:
                        dt_s = f"{digits[:2]}.{digits[2:4]}.{digits[4:8]}"
                    elif len(digits) == 9 and digits[4] == "0":
                        dt_s = f"{digits[:2]}.{digits[2:4]}.{digits[5:9]}"
                    else:
                        dt_s = fixed_s
                    try:
                        dt_o = pd.to_datetime(dt_s, dayfirst=True)
                    except Exception:
                        dt_o = pd.Timestamp.min
                    slots[sid].append({
                        "dt": dt_o,
                        "date": dt_s,
                        "team": item.get("team", blk.team_name or sid),
                        "df": df_item,
                        "sig": sig_item,
                    })

            if 3 > len(slots["main"]) or 3 > len(slots["cand_1"]):
                messagebox.showwarning(
                    "Недостаточно матчей",
                    f"Загрузите ZIP-архив (3–5 игр на команду).\n"
                    f"Сейчас в памяти: Команда А — {len(slots['main'])} игр, Команда Б — {len(slots['cand_1'])} игр.",
                    parent=win,
                )
                return

            w, _ = summarize_accuracy(df_holder["df"])
            next_match_date = str(
                mdate_var.get() or up_ctx.get("match_date") or up_ctx.get("date") or ""
            ).strip()
            pa = analyze_team_steps(slots["main"], w, upcoming_match_date=next_match_date)
            pb = analyze_team_steps(slots["cand_1"], w, upcoming_match_date=next_match_date)
            res = evaluate_positional_matrix(
                pa, pb, w,
                city_name=city_var.get(),
                match_date=mdate_var.get(),
                up_ctx=up_ctx,
            )

            row_dict = {
                "Дата": "", "Команда А": pa["team"], "Команда Б": pb["team"], "Факт счёт": "",

                "Проверка": "⏳ Ждёт дату и счёт",
                "Индекс А vs Б": f"{res['diff']:+.2f}",
                "Сигнал модели (5 игр + Б.Г. Чирва)": res["sig"],
                "Итоговый комментарий": res["comment"],
                "Пошаговый разбор": res["steps_detail"],
                "Игр в серии": f"{pa['n']} vs {pb['n']}",
                "А: Серия (снизу вверх)": pa["dates"], "Б: Серия (снизу вверх)": pb["dates"],
                "А: xT": res["xt_a"], "Б: xT": res["xt_b"],
                "А: Стаб %": res["stab_a"], "Б: Стаб %": res["stab_b"],
                "А: Тренд посл.": res["tr_a"], "Б: Тренд посл.": res["tr_b"],
                "А: ЗА<=35м %": res["az_a"], "Б: ЗА<=35м %": res["az_b"],
                "А: Штрафная %": res["bx_a"], "Б: Штрафная %": res["bx_b"],
                "А: Линия (свеж.)": f"{res['ln_a']}м", "Б: Линия (свеж.)": f"{res['ln_b']}м",
            }

            df_cur = df_holder["df"]
            target_idx = None
            if not df_cur.empty and "Команда А" in df_cur.columns and "Команда Б" in df_cur.columns:
                dup_mask = (
                    (df_cur["Команда А"].astype(str).str.strip() == pa["team"]) &
                    (df_cur["Команда Б"].astype(str).str.strip() == pb["team"]) &
                    (df_cur["Факт счёт"].astype(str).str.strip() == "")
                )
                if dup_mask.any():
                    target_idx = int(df_cur[dup_mask].index[-1])

            if target_idx is not None:
                for col_k, val_v in row_dict.items():
                    df_holder["df"].at[target_idx, col_k] = str(val_v)
                active_iid = str(target_idx)
            else:
                str_row = {k: str(v) for k, v in row_dict.items()}
                df_holder["df"] = pd.concat([df_holder["df"], pd.DataFrame([str_row])], ignore_index=True).fillna("")
                active_iid = str(len(df_holder["df"]) - 1)

            save_db()
            tree.selection_set(active_iid)
            tree.focus(active_iid)
            tree.see(active_iid)
            comment_box.delete("1.0", tk.END)
            comment_box.insert("1.0", f"{res['comment']}\n{res['steps_detail']}")
        except Exception as err:
            messagebox.showerror("Ошибка расчёта", str(err), parent=win)

    def apply_score():
        sel = tree.selection()
        if not sel:
            messagebox.showwarning("Выберите матч", "Выделите строку в таблице, впишите Дату игры и Счёт.", parent=win)
            return
        dt_val = mdate_var.get().strip()
        sc = score_var.get().strip().replace("-", ":")
        if not dt_val or not re.fullmatch(r"\d+:\d+", sc):
            messagebox.showwarning("Дата и счёт", "Укажите и Дату игры (ДД.ММ.ГГГГ), и Счёт (например 2:1).", parent=win)
            return
        idx = int(sel[0])
        df_holder["df"].at[idx, "Дата"] = dt_val
        df_holder["df"].at[idx, "Факт счёт"] = sc
        for i, r in df_holder["df"].iterrows():
            df_holder["df"].at[i, "Проверка"] = _evaluate_row_check(r)
        save_db()
    def delete_selected():
        sel = tree.selection()
        if not sel:
            messagebox.showwarning("Выберите строку", "Выделите одну или несколько строк для удаления.", parent=win)
            return
        if not messagebox.askyesno("Удаление", f"Удалить выбранные записи ({len(sel)}) из базы?", parent=win):
            return
        df_holder["df"] = df_holder["df"].drop(index=[int(x) for x in sel]).reset_index(drop=True)
        save_db()

    def export_xls_db():
        if df_holder["df"].empty:
            return
        sp = filedialog.asksaveasfilename(parent=win, defaultextension=".xls", initialfile="Football_Self_Learning_DB", filetypes=[("Excel 2003 (*.xls)", "*.xls")])
        if sp:
            exp_df = df_holder["df"].copy()
            for col in exp_df.columns:
                exp_df[col] = exp_df[col].astype(str).str.replace("Δ", "d", regex=False)
                if col not in ("Дата", "Команда А", "Команда Б", "Сигнал модели (5 игр + Б.Г. Чирва)", "Итоговый комментарий", "Пошаговый разбор", "Проверка"):
                    exp_df[col] = exp_df[col].apply(lambda v: f"'{v}" if re.match(r"^[+-]?\d+[./]\d+$", v.strip()) else v)
            roles = ["verdict" if "✅" in str(x) else ("team_a" if "❌" in str(x) else "norm") for x in exp_df["Проверка"]]
            save_football_reports(exp_df, sp, sheet_name="База_Обучения", row_roles=roles)
            messagebox.showinfo("Сохранено", f"База сохранена для Excel 2003:\n{sp}.xls", parent=win)

    def import_scores_from_file():
        p = filedialog.askopenfilename(
            parent=win,
            title="Выберите CSV или XLS файл с проставленными датами и счетами",
            filetypes=[("CSV / Excel 2003", "*.csv;*.xls;*.html"), ("Все файлы", "*.*")],
        )
        if not p:
            return
        imp = None
        if p.lower().endswith((".xls", ".html", ".htm")):
            try:
                tables = pd.read_html(p, encoding="utf-8")
                if tables:
                    imp = tables[0].astype(str)
            except Exception:
                imp = None
        if imp is None:
            for enc in ("utf-8-sig", "cp1251", "utf-8"):
                try:
                    imp = pd.read_csv(p, sep=";", encoding=enc, dtype=str, keep_default_na=False)
                    break
                except Exception:
                    continue
        if imp is None or imp.empty or "Команда А" not in imp.columns or "Факт счёт" not in imp.columns:
            messagebox.showwarning("Ошибка формата", "В файле не найдены столбцы «Команда А», «Команда Б» и «Факт счёт».", parent=win)
            return

        imp = imp.fillna("").replace({"nan": "", "NaN": ""})
        updated_cnt = 0
        for _, r_imp in imp.iterrows():
            ta_i = str(r_imp.get("Команда А", "")).strip()
            tb_i = str(r_imp.get("Команда Б", "")).strip()
            dt_i = str(r_imp.get("Дата", "")).strip()
            sc_i = str(r_imp.get("Факт счёт", "")).strip().replace("-", ":")
            if not ta_i or not tb_i or not dt_i or not re.fullmatch(r"\d+:\d+", sc_i):
                continue
            mask = (
                (df_holder["df"]["Команда А"].astype(str).str.strip() == ta_i) &
                (df_holder["df"]["Команда Б"].astype(str).str.strip() == tb_i)
            )
            if mask.any():
                idx = df_holder["df"][mask].index[-1]
                df_holder["df"].at[idx, "Дата"] = dt_i
                df_holder["df"].at[idx, "Факт счёт"] = sc_i
                updated_cnt += 1

        for i, r in df_holder["df"].iterrows():
            df_holder["df"].at[i, "Проверка"] = _evaluate_row_check(r)

        save_db()
        messagebox.showinfo("Импорт завершён", f"Обновлено завершённых матчей: {updated_cnt}. Статистика пересчитана.", parent=win)

    tk.Button(bar, text="➕ Рассчитать текущие 2 команды", bg="#5865f2", fg="white", font=("Arial", 8, "bold"), command=add_current_from_app).pack(side=tk.LEFT, padx=(0, 8))
    tk.Label(bar, text="Город:", bg="#282b30", fg="#dcddde", font=("Arial", 8)).pack(side=tk.LEFT)
    tk.Entry(bar, textvariable=city_var, width=11, bg="#1e2124", fg="white", insertbackground="white", exportselection=False).pack(side=tk.LEFT, padx=(3, 6))
    tk.Label(bar, text="Дата игры:", bg="#282b30", fg="#dcddde", font=("Arial", 8)).pack(side=tk.LEFT)
    tk.Entry(bar, textvariable=mdate_var, width=10, bg="#1e2124", fg="white", insertbackground="white", exportselection=False).pack(side=tk.LEFT, padx=(3, 6))
    tk.Label(bar, text="Счёт:", bg="#282b30", fg="#dcddde", font=("Arial", 8)).pack(side=tk.LEFT)
    tk.Entry(bar, textvariable=score_var, width=6, bg="#1e2124", fg="white", insertbackground="white", exportselection=False).pack(side=tk.LEFT, padx=(3, 6))
    tk.Button(bar, text="💾 Записать дату и счёт", bg="#3ba55c", fg="white", font=("Arial", 8, "bold"), command=apply_score).pack(side=tk.LEFT, padx=3)
    tk.Button(bar, text="🗑 Удалить выбранное", bg="#ed4245", fg="white", font=("Arial", 8, "bold"), command=delete_selected).pack(side=tk.LEFT, padx=4)
    tk.Button(bar, text="📊 В Excel 2003 (.xls)", bg="#faa61a", fg="#18191c", font=("Arial", 8, "bold"), command=export_xls_db).pack(side=tk.RIGHT)
    tk.Button(bar, text="📥 Импорт счётов (CSV/XLS)", bg="#4f545c", fg="white", font=("Arial", 8, "bold"), command=import_scores_from_file).pack(side=tk.RIGHT, padx=(0, 6))

    refresh_view()
