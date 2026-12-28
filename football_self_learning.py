import os
import re
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import numpy as np
import pandas as pd
from flashscore_engine import build_match_signature, compute_similarity_details
from football_excel_2003 import save_football_reports

def get_learning_db_path():
    if getattr(sys, "frozen", False):
        base_dir = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_dir, "football_self_learning_db.csv")

def _compute_shannon_entropy(df_match):
    """Уравнение 1: Пространственная структура (0..1) по 24 зонам поля."""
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
    """Уравнение 3: Расстояние (в метрах) между линией защиты и линией атаки."""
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
        xt_vals[(xs >= 88.5) & (ys >= 20.0) & (48.0 >= ys)] = 0.180  # центр штрафной (85% голов по Чирве)
        xt_vals[(xs >= 98.0) & (ys >= 25.0) & (43.0 >= ys)] = 0.280  # вратарская площадь
        xt_score = round(float(np.mean(xt_vals)) * 100.0, 2)
    else:
        az = raw_info.get("att_zone_pct", 20.0)
        bx = raw_info.get("box_pct", 5.0)
        xt_score = round(1.2 + az * 0.055 + bx * 0.16, 2)

    poss = raw_info.get("poss", 50.0)
    box = max(raw_info.get("box_pct", 3.0), 0.8)
    sterility_idx = round(poss / box, 1)
    return xt_score, sterility_idx, gf, ga

def summarize_accuracy(hist_df):
    """Честный подсчёт точности прогнозов по завершённым матчам базы."""
    w = {"w_eff": 1.00, "w_xt": 1.35, "w_goals": 1.20, "trap_line": 54.5, "bus_line": 51.5}
    if hist_df is None or hist_df.empty or "Факт счёт" not in hist_df.columns:
        return w, "Готов к анализу (Биллинг + Нелинейный шум) | 0 завершённых матчей"

    valid_mask = (
        hist_df["Дата"].astype(str).str.strip().ne("") &
        hist_df["Факт счёт"].astype(str).str.strip().str.match(r"^\d+:\d+$")
    )
    played = hist_df[valid_mask].copy()
    if played.empty:
        return w, "Готов к анализу (Биллинг + Нелинейный шум) | 0 завершённых матчей"

    chk_col = played["Проверка"].astype(str) if "Проверка" in played.columns else pd.Series([], dtype=str)
    hits = int(chk_col.str.contains("✅", na=False).sum())
    misses = int(chk_col.str.contains("❌", na=False).sum())
    active = hits + misses
    if active == 0:
        return w, f"Готов к анализу | Завершено игр: {len(played)}"
    acc = hits / active * 100.0
    return w, f"Точность прогнозов: {hits} из {active} ({acc:.1f}%) | Завершено игр: {len(played)}"
def analyze_team_steps(items_list, w):
    """Разбор серии (3..5 игр снизу вверх): автоматический Биллинг класса + направленный нелинейный шум."""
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
    for m in seq:
        raw = m["sig"]["raw_info"]
        df_m = m.get("df")
        xt_val, ster_val, gf, ga = _compute_xt_and_sterility(df_m, raw)
        h_val = _compute_shannon_entropy(df_m)
        spread_val = _compute_line_spread(df_m)
        az = raw.get("att_zone_pct", 0.0)
        box = raw.get("box_pct", 0.0)
        pps = raw.get("passes_per_shot", 40.0)
        passes = raw.get("passes", 360.0)
        line = raw.get("avg_x", 52.5)

        tau_val = passes / (100.0 * max(xt_val * np.sqrt(max(box, 0.5)), 0.5))

        eff_xt = xt_val
        if gf >= 0 and ga >= 0 and ga > gf and xt_val > 2.8:
            eff_xt = round(2.8 + (xt_val - 2.8) * 0.45, 2)

        c1 = (az >= 16.0 or eff_xt >= 3.1)
        c2 = (box >= 3.2)
        c3 = (42.0 >= pps) or (47.5 >= line and 46.0 >= pps)
        passed = int(c1) + int(c2) + int(c3)
        is_ok = (passed >= 2)

        goal_bonus = 0.0
        if gf >= 0 and ga >= 0:
            goal_bonus = w["w_goals"] * ((gf - ga) * 1.5 + (1.2 if gf >= 2 else (-0.8 if gf == 0 else 0.0)))

        step_score = (
            w["w_eff"] * (az * 0.80 + box * 2.05) +
            w["w_xt"] * eff_xt * 2.25 +
            goal_bonus -
            max(0.0, pps - 36.0) * 0.20 -
            max(0.0, ster_val - 16.0) * 0.22
        )
        step_records.append({
            "dt": m["dt"],
            "date": m["date"],
            "team": m["team"],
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
        })

    w_steps = np.linspace(0.65, 1.35, n)
    w_steps = w_steps / np.sum(w_steps)

    eff_xt_w = float(sum(wk * s["eff_xt"] for wk, s in zip(w_steps, step_records)))
    az_w = float(sum(wk * s["raw"].get("att_zone_pct", 20.0) for wk, s in zip(w_steps, step_records)))
    bx_w = float(sum(wk * s["raw"].get("box_pct", 5.0) for wk, s in zip(w_steps, step_records)))
    ln_w = float(sum(wk * s["raw"].get("avg_x", 52.5) for wk, s in zip(w_steps, step_records)))
    poss_w = float(sum(wk * s["raw"].get("poss", 50.0) for wk, s in zip(w_steps, step_records)))
    passes_w = float(sum(wk * s["raw"].get("passes", 360.0) for wk, s in zip(w_steps, step_records)))
    ster_w = float(sum(wk * s["sterility"] for wk, s in zip(w_steps, step_records)))

    # 1. АВТОМАТИЧЕСКИЙ БИЛЛИНГ КЛАССА КОМАНДЫ (работает как при наличии голов, так и при gf == -1)
    wins = sum(1 for s in step_records if s["gf"] >= 0 and s["gf"] > s["ga"])
    draws = sum(1 for s in step_records if s["gf"] >= 0 and s["gf"] == s["ga"])
    losses = sum(1 for s in step_records if s["gf"] >= 0 and s["ga"] > s["gf"])

    # Территориальный и игровой класс (владение, культура паса, контроль чужой половины, качество в штрафной)
    ctrl_billing = (
        (poss_w - 50.0) * 0.42 +
        (passes_w - 380.0) * 0.025 +
        (ln_w - 51.0) * 0.85 +
        max(0.0, bx_w - 3.5) * 1.15 -
        max(0.0, ster_w - 17.5) * 0.25
    )

    res_pts = 0.0
    gd_w = 0.0
    w_known = 0.0
    for wk, s in zip(w_steps, step_records):
        if s["gf"] >= 0 and s["ga"] >= 0:
            pts = 3.0 if s["gf"] > s["ga"] else (1.0 if s["gf"] == s["ga"] else -1.5)
            res_pts += wk * pts
            gd_w += wk * (s["gf"] - s["ga"])
            w_known += wk

    if w_known > 0:
        results_billing = (res_pts / w_known) * 3.40 + (gd_w / w_known) * 2.20
        billing_score = ctrl_billing + results_billing
    else:
        billing_score = ctrl_billing * 1.45

    is_top_billing = (billing_score >= 8.5 and losses == 0) or (billing_score >= 10.5 and 1 >= losses)
    is_weak_billing = (1.0 >= billing_score) or (losses >= 3)

    # 2. НАПРАВЛЕННЫЙ НЕЛИНЕЙНЫЙ ШУМ (флуктуации последних 2 игр относительно медианного почерка)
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
    is_auto = (0.018 >= h_delta and eff_xt_w >= 2.70 and bx_w >= 3.80)
    is_fearful = (tau_shift >= 0.20)
    is_bold = (-0.15 >= tau_shift and eff_xt_w >= 2.70)

    xi_plus = 0.0
    if late_xt > med_xt * 1.12 and late_bx >= med_bx:
        xi_plus += 3.0
    if is_bold:
        xi_plus += 2.0

    xi_minus = 0.0
    if is_panic:
        xi_minus += 4.5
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

    is_spring = (-1.0 >= luck_delta and eff_xt_w >= 2.75 and 1 >= losses)
    is_overheated = (luck_delta >= 1.5 and 2.85 > eff_xt_w and not is_top_billing)
    is_hangover = (last_s["gf"] >= 0 and last_s["ga"] >= 0 and (last_s["gf"] - last_s["ga"]) >= 3 and 4 >= last_gap and not is_top_billing)

    e_drain = ((passes_w / 420.0) + (az_w / 24.0)) * (6.0 / max(avg_rest_days, 2.5))
    fatigue_pen = 1.2 if (e_drain >= 2.15 and is_top_billing) else (2.5 if e_drain >= 2.05 else 0.0)

    recent_wins = sum(1 for s in step_records[-2:] if s["gf"] >= 0 and s["gf"] > s["ga"])
    high_line_vuln = (
        ln_w >= w["trap_line"] and
        not is_auto and
        recent_wins == 0 and
        (is_panic or is_split or ster_w >= 16.0)
    )

    emo_shift = 3.5 if is_spring else (-3.0 if is_overheated else (-2.0 if is_hangover else 0.0))
    total_power = (
        billing_score +
        az_w * 0.65 +
        bx_w * 1.95 +
        eff_xt_w * 2.90 -
        max(0.0, ster_w - 15.5) * 0.30 +
        (3.0 if is_auto else 0.0) +
        xi_plus -
        xi_minus +
        emo_shift -
        fatigue_pen
    )

    tags_plus = set()
    tags_minus = set()
    if is_top_billing:
        tags_plus.add("billing_top")
    if is_auto:
        tags_plus.add("auto")
    if is_bold or xi_plus >= 3.0:
        tags_plus.add("surge")
    if is_spring:
        tags_plus.add("spring")

    if is_weak_billing:
        tags_minus.add("billing_weak")
    if is_panic:
        tags_minus.add("panic")
    if is_fearful:
        tags_minus.add("fearful")
    if is_split:
        tags_minus.add("split")
    if is_overheated:
        tags_minus.add("overheated")
    if is_hangover:
        tags_minus.add("hangover")
    if fatigue_pen >= 2.0:
        tags_minus.add("fatigue")
    if high_line_vuln:
        tags_minus.add("high_line")

    return {
        "team": seq[0]["team"],
        "n": n,
        "dates": " -> ".join(m["date"] for m in seq),
        "rest_days": avg_rest_days,
        "fatigued": (fatigue_pen >= 2.0),
        "steps": step_records,
        "power": round(float(total_power), 2),
        "billing": round(float(billing_score), 2),
        "xi_net": round(float(xi_plus - xi_minus), 2),
        "is_spring": is_spring,
        "is_panic": is_panic,
        "high_line_vuln": high_line_vuln,
        "tags_plus": tags_plus,
        "tags_minus": tags_minus,
        "ln_w": round(ln_w, 1),
    }

def _build_human_summary(fav, und, prof_fav, prof_und, mode):
    """Формирует прямой, чистый прогноз на русском языке без двойных стандартов и без оговорок."""
    # Вычитаем общие плюсы и минусы, чтобы никогда не повторять одно и то же у обеих команд
    uniq_plus_fav = [k for k in ("billing_top", "auto", "surge", "spring") if k in prof_fav["tags_plus"] and k not in prof_und["tags_plus"]]
    uniq_minus_und = [k for k in ("billing_weak", "high_line", "panic", "split", "fearful", "overheated", "fatigue", "hangover") if k in prof_und["tags_minus"] and k not in prof_fav["tags_minus"]]

    if mode == "draw":
        return (
            f"Ожидается закрытая, равная игра с высокой вероятностью НИЧЬЕЙ (Х). "
            f"{fav} и {und} идут в сопоставимом тонусе и нейтрализуют сильные стороны друг друга."
        )

    if mode == "trap":
        why_und = _MINUS_TEXT[uniq_minus_und[0]] if uniq_minus_und else f"слишком высоко открывает защиту ({prof_und['ln_w']}м) при сбое структуры"
        why_fav = _PLUS_TEXT[uniq_plus_fav[0]] if uniq_plus_fav else "грамотно держит компактность и остро отвечает на контратаках"
        return (
            f"Фаворит — {fav} (ставка 1Х/Х2), аутсайдер — {und}. "
            f"{und} {why_und}, чем {fav} воспользуется в быстрых ответных атаках ({why_fav})."
        )

    parts = [f"Фаворит — {fav}, аутсайдер — {und}."]
    if uniq_plus_fav:
        reasons = ", ".join(_PLUS_TEXT[k] for k in uniq_plus_fav[:2])
        parts.append(f"Преимущество {fav}: команда {reasons}.")
    else:
        parts.append(f"Преимущество {fav}: выше класс контроля мяча и плотнее давление на штрафную соперника.")

    if uniq_minus_und:
        parts.append(f"Уязвимость {und}: команда {_MINUS_TEXT[uniq_minus_und[0]]}.")

    return " ".join(parts)

def evaluate_positional_matrix(prof_a, prof_b, w):
    """Сравнение биллинга, геометрии и нелинейного шума двух команд с выдачей однозначного прогноза."""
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
    xt_a = round(float(sum(wk * s["eff_xt"] for wk, s in zip(w_steps, sub_a))), 2)
    xt_b = round(float(sum(wk * s["eff_xt"] for wk, s in zip(w_steps, sub_b))), 2)

    if xt_a >= 3.5 and xt_b >= 3.5 and bx_a >= 5.8 and bx_b >= 5.8:
        tot_h = "ТБ 2.5"
    elif (2.3 >= xt_a and 3.2 >= bx_a) or (2.3 >= xt_b and 3.2 >= bx_b):
        tot_h = "ТМ 2.5"
    else:
        tot_h = "Тотал 2–3"

    net = round(prof_a["power"] - prof_b["power"], 2)

    if prof_a["high_line_vuln"] and not prof_b["high_line_vuln"] and not prof_b["is_panic"] and w["bus_line"] >= ln_b:
        sig = f"Фаворит: {tb} (Х2) — контратака против высокой линии | {tot_h}"
        cmt = _build_human_summary(tb, ta, prof_b, prof_a, "trap")
    elif prof_b["high_line_vuln"] and not prof_a["high_line_vuln"] and not prof_a["is_panic"] and w["bus_line"] >= ln_a:
        sig = f"Фаворит: {ta} (1Х) — контратака против высокой линии | {tot_h}"
        cmt = _build_human_summary(ta, tb, prof_a, prof_b, "trap")
    elif 2.2 >= abs(net) and 0.45 >= abs(xt_a - xt_b) and not (prof_a["is_spring"] ^ prof_b["is_spring"]):
        sig = f"НИЧЬЯ (Х) — равное противостояние | {tot_h}"
        cmt = _build_human_summary(ta, tb, prof_a, prof_b, "draw")
    elif net > 0:
        caution = "1Х" if (prof_a["fatigued"] or -8.0 > tr_a) else "П1 / 1Х"
        sig = f"Фаворит: {ta} ({caution}) | {tot_h}"
        cmt = _build_human_summary(ta, tb, prof_a, prof_b, "fav")
    else:
        caution = "Х2" if (prof_b["fatigued"] or -8.0 > tr_b) else "П2 / Х2"
        sig = f"Фаворит: {tb} ({caution}) | {tot_h}"
        cmt = _build_human_summary(tb, ta, prof_b, prof_a, "fav")

    return {
        "diff": net,
        "sig": sig,
        "comment": cmt,
        "steps_detail": " || ".join(step_lines),
        "az_a": az_a, "az_b": az_b, "bx_a": bx_a, "bx_b": bx_b,
        "xt_a": xt_a, "xt_b": xt_b, "ln_a": ln_a, "ln_b": ln_b,
        "tr_a": f"{tr_a:+.1f}", "tr_b": f"{tr_b:+.1f}",
        "stab_a": f"{ch_a}/{k_len}", "stab_b": f"{ch_b}/{k_len}",
    }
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
    win.title("🧠 Прогноз матча (по 5 последним играм снизу вверх)")
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry(f"{min(1360, int(sw * 0.96))}x{min(800, int(sh * 0.90))}")
    win.configure(bg="#18191c")

    calib_var = tk.StringVar(value="")
    score_var = tk.StringVar(value="")
    mdate_var = tk.StringVar(value="")
    raw_df = pd.read_csv(db_path, sep=";", encoding="utf-8-sig", dtype=str, keep_default_na=False) if os.path.exists(db_path) else pd.DataFrame()
    if not raw_df.empty:
        raw_df = raw_df.fillna("").replace({"nan": "", "NaN": ""})
    df_holder = {"df": raw_df}

    top = tk.Frame(win, bg="#202225", padx=12, pady=8)
    top.pack(fill=tk.X)
    tk.Label(top, text="🧠 АНАЛИЗ СВЕЖИХ СЕРИЙ (3–5 ИГР) И ИТОГОВЫЙ ПРОГНОЗ", bg="#202225", fg="#c084fc", font=("Arial", 10, "bold")).pack(side=tk.LEFT)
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
        ("cmt", "Понятный прогноз (кто фаворит, аутсайдер или ничья и почему)", 400),
        ("da", "Серия А (снизу вверх)", 150), ("db", "Серия Б (снизу вверх)", 150),
        ("xt", "Угроза xT", 105), ("az", "ЗА / Штр %", 105), ("ln", "Линия м", 90),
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
            if not mdate_var.get().strip() and up_ctx.get("date"):
                mdate_var.set(str(up_ctx.get("date", "")).strip())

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
                        sig_item = build_match_signature(df_item, item.get("team", blk.team_name or sid))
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
            pa = analyze_team_steps(slots["main"], w)
            pb = analyze_team_steps(slots["cand_1"], w)
            res = evaluate_positional_matrix(pa, pb, w, city_name=city_var.get(), match_date=mdate_var.get())

            auto_dt = mdate_var.get().strip()
            row_dict = {
                "Дата": auto_dt, "Команда А": pa["team"], "Команда Б": pb["team"], "Факт счёт": "",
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
