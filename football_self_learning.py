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

        # Контекстная оценка xT: отделяем "навал проигрывающего" от реального класса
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
    passes_w = float(sum(wk * s["raw"].get("passes", 360.0) for wk, s in zip(w_steps, step_records)))
    ster_w = float(sum(wk * s["sterility"] for wk, s in zip(w_steps, step_records)))

    # 1. АВТОМАТИЧЕСКИЙ БИЛЛИНГ КЛАССА КОМАНДЫ (результаты + голы + контроль территории)
    wins = sum(1 for s in step_records if s["gf"] >= 0 and s["gf"] > s["ga"])
    draws = sum(1 for s in step_records if s["gf"] >= 0 and s["gf"] == s["ga"])
    losses = sum(1 for s in step_records if s["gf"] >= 0 and s["ga"] > s["gf"])
    known_games = wins + draws + losses

    res_pts = 0.0
    gd_w = 0.0
    for wk, s in zip(w_steps, step_records):
        if s["gf"] >= 0 and s["ga"] >= 0:
            pts = 3.0 if s["gf"] > s["ga"] else (1.0 if s["gf"] == s["ga"] else -1.5)
            res_pts += wk * pts
            gd_w += wk * (s["gf"] - s["ga"])

    # Базовый биллинг объединяет реальные очки/голы серии и позиционный контроль мяча
    billing_score = (
        res_pts * 3.80 +
        gd_w * 2.40 +
        max(0.0, ln_w - 50.0) * 0.55 +
        max(0.0, passes_w - 380.0) * 0.015 +
        bx_w * 0.90
    )
    is_top_billing = (billing_score >= 9.5 and losses == 0) or (billing_score >= 11.0 and wins >= 2)
    is_weak_billing = (1.5 >= billing_score) or (losses >= 3)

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

    # Конструктивный шум прорыва (xi_plus): скачок остроты и вертикальности относительно собственной медианы
    xi_plus = 0.0
    if late_xt > med_xt * 1.12 and late_bx >= med_bx:
        xi_plus += 3.0
    if is_bold:
        xi_plus += 2.0

    # Деструктивный шум распада (xi_minus): суета, передержка, разрыв линий, навал отчаяния в проигрышах
    xi_minus = 0.0
    if is_panic:
        xi_minus += 4.5
    if is_fearful:
        xi_minus += 2.0
    if is_split:
        xi_minus += 2.2
    if losses >= 2 and any(s["ga"] > s["gf"] and s["xt"] > 3.1 for s in step_records[-2:]):
        xi_minus += 2.5  # шум безнадёжного навала в проигранных играх

    # Эмоциональный маятник (с защитой побеждающего лидера от ложного штрафа за "перегрев")
    recent_g = [s for s in step_records[-3:] if s["gf"] >= 0]
    luck_delta = float(sum(s["gf"] - 0.42 * s["eff_xt"] for s in recent_g)) if recent_g else 0.0
    last_s = step_records[-1]
    last_gap = (last_s["dt"] - step_records[-2]["dt"]).days if n >= 2 and last_s["dt"] != pd.Timestamp.min and step_records[-2]["dt"] != pd.Timestamp.min else 7

    is_spring = (-1.0 >= luck_delta and eff_xt_w >= 2.75 and 1 >= losses)
    is_overheated = (luck_delta >= 1.5 and 2.85 > eff_xt_w and not is_top_billing)
    is_hangover = (last_s["gf"] >= 0 and last_s["ga"] >= 0 and (last_s["gf"] - last_s["ga"]) >= 3 and 4 >= last_gap and not is_top_billing)

    e_drain = ((passes_w / 420.0) + (az_w / 24.0)) * (6.0 / max(avg_rest_days, 2.5))
    fatigue_pen = 1.2 if (e_drain >= 2.15 and is_top_billing) else (2.5 if e_drain >= 2.05 else 0.0)

    # Ловушка высокой линии срабатывает только если лидер реально потерял управляемость (нет побед в свежих турах + деструктивный шум)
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

    # Набор тегов для дифференциального сравнения (без дублей и двойных стандартов)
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
_PLUS_TEXT = {
    "billing_top": "превосходит соперника по классу и стабильности побед в серии",
    "auto": "слаженно и остро доводит мяч в центр штрафной",
    "surge": "поймала импульс прорыва и атакует смело, без лишней возни",
    "spring": "создаёт много моментов и заряжена на прорыв реализации",
}

_MINUS_TEXT = {
    "billing_weak": "уступает в классе и часто теряет очки в последних турах",
    "panic": "сбивается на суетливые передачи без реальной остроты",
    "fearful": "перестраховывается и затягивает розыгрыш поперёк поля",
    "split": "допускает опасный разрыв между защитой и нападением",
    "overheated": "в прошлых играх забивала неочевидные мячи и рискует сбавить обороты",
    "hangover": "может выйти расслабленной после крупной победы на коротком отдыхе",
    "fatigue": "накопила усталость из-за плотного календаря",
    "high_line": "слишком высоко открывает тылы при потере структуры",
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
