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

def _compute_xt_and_sterility(df_match, raw_info):
    """Слой 1–2: Ожидаемая угроза зон xT (Д. Самптер) и индекс стерильного владения (Андерсон-Салли / Рип)."""
    gf, ga = -1, -1
    if df_match is not None and len(df_match) > 0:
        if "goals_for" in df_match.columns and "goals_against" in df_match.columns:
            try:
                gf = int(float(df_match["goals_for"].dropna().iloc[0]))
                ga = int(float(df_match["goals_against"].dropna().iloc[0]))
            except Exception:
                gf, ga = -1, -1

    if df_match is not None and len(df_match) > 0 and "field_x" in df_match.columns and "field_y" in df_match.columns:
        xs = pd.to_numeric(df_match["field_x"], errors="coerce").fillna(52.5).values
        ys = pd.to_numeric(df_match["field_y"], errors="coerce").fillna(34.0).values
        xt_vals = np.full(len(xs), 0.012, dtype=float)
        xt_vals[(xs >= 60.0) & (xs < 75.0)] = 0.025
        xt_vals[(xs >= 75.0) & (xs < 88.5)] = 0.055
        xt_vals[(xs >= 88.5) & ((ys < 20.0) | (ys > 48.0))] = 0.075
        xt_vals[(xs >= 88.5) & (ys >= 20.0) & (ys <= 48.0)] = 0.180  # центр штрафной (85% голов по Чирве)
        xt_vals[(xs >= 98.0) & (ys >= 25.0) & (ys <= 43.0)] = 0.280  # вратарская площадь
        xt_score = round(float(np.mean(xt_vals)) * 100.0, 2)
    else:
        az = raw_info.get("att_zone_pct", 20.0)
        bx = raw_info.get("box_pct", 5.0)
        xt_score = round(1.2 + az * 0.055 + bx * 0.16, 2)

    poss = raw_info.get("poss", 50.0)
    box = max(raw_info.get("box_pct", 3.0), 0.8)
    sterility_idx = round(poss / box, 1)
    return xt_score, sterility_idx, gf, ga

def recalculate_weights(hist_df):
    """Калибровка весов модели СТРОГО по строкам, где заполнены и Дата, и Факт счёт (X:Y)."""
    w = {"w_eff": 1.00, "w_xt": 1.35, "w_goals": 1.20, "trap_line": 53.8, "bus_line": 47.5}
    if hist_df is None or hist_df.empty or "Факт счёт" not in hist_df.columns:
        return w, "Базовые веса (Чирва + Самптер xT + Голы по шагам + Годик) | 0 завершённых матчей"

    valid_mask = (
        hist_df["Дата"].astype(str).str.strip().ne("") &
        hist_df["Факт счёт"].astype(str).str.strip().str.match(r"^\d+:\d+$")
    )
    played = hist_df[valid_mask].copy()
    n_p = len(played)
    if n_p < 3:
        return w, f"Базовые веса (учтено {n_p} игр — калибровка с 3 игр)"

    eff_h = dg_h = 0
    for _, r in played.iterrows():
        try:
            ga, gb = [int(x) for x in str(r["Факт счёт"]).split(":")]
            idx_v = float(str(r.get("Индекс А vs Б", "0")).replace("+", "").replace(",", "."))
            da = float(str(r.get("А: ЗА<=35м %", "0")).replace(",", ".")) + 2.0 * float(str(r.get("А: Штрафная %", "0")).replace(",", "."))
            db = float(str(r.get("Б: ЗА<=35м %", "0")).replace(",", ".")) + 2.0 * float(str(r.get("Б: Штрафная %", "0")).replace(",", "."))
            if (idx_v > 0 and ga >= gb) or (idx_v < 0 and gb >= ga):
                eff_h += 1
            if (da > db and ga >= gb) or (db > da and gb >= ga):
                dg_h += 1
        except Exception:
            continue

    alpha = min(n_p / 20.0, 0.65)
    acc_eff, acc_dg = eff_h / n_p, dg_h / n_p
    w["w_eff"] = round((1 - alpha) * 1.00 + alpha * (acc_eff * 1.45), 2)
    w["w_xt"] = round((1 - alpha) * 1.35 + alpha * (acc_dg * 1.80), 2)
    info = f"Обучено на {n_p} играх | Точность (1Х/Х2): Индекс={acc_eff*100:.0f}% (вес {w['w_eff']}), Зоны/xT={acc_dg*100:.0f}% (вес {w['w_xt']})"
    return w, info

def analyze_team_steps(items_list, w):
    """Разбор серии команды снизу вверх (3..5 игр) по 5 слоям: Чирва + Самптер xT + Стерильность + Годик + Реальные голы."""
    seq = sorted(items_list, key=lambda x: x["dt"])[-5:]
    n = len(seq)

    dts = [m["dt"] for m in seq if m["dt"] != pd.Timestamp.min]
    if len(dts) >= 2:
        gaps = [(dts[i + 1] - dts[i]).days for i in range(len(dts) - 1) if (dts[i + 1] - dts[i]).days > 0]
        avg_rest_days = round(float(np.mean(gaps)), 1) if gaps else 7.0
    else:
        avg_rest_days = 7.0
    is_fatigued = (avg_rest_days <= 4.3 and n >= 4)

    step_records = []
    for m in seq:
        raw = m["sig"]["raw_info"]
        xt_val, ster_val, gf, ga = _compute_xt_and_sterility(m.get("df"), raw)
        az = raw.get("att_zone_pct", 0.0)
        box = raw.get("box_pct", 0.0)
        pps = raw.get("passes_per_shot", 40.0)
        line = raw.get("avg_x", 52.5)

        c1 = (az >= 16.0 or xt_val >= 3.2)
        c2 = (box >= 3.2)
        c3 = (pps <= 42.0) or (line <= 47.5 and pps <= 46.0)
        passed = int(c1) + int(c2) + int(c3)
        is_ok = (passed >= 2)

        goal_bonus = 0.0
        if gf >= 0 and ga >= 0:
            goal_bonus = w["w_goals"] * ((gf - ga) * 1.4 + (1.0 if gf >= 2 else (-0.8 if gf == 0 else 0.0)))

        step_score = (
            w["w_eff"] * (az * 0.85 + box * 2.1) +
            w["w_xt"] * xt_val * 2.2 +
            goal_bonus -
            max(0.0, pps - 35.0) * 0.22 -
            max(0.0, ster_val - 16.0) * 0.25
        )
        step_records.append({
            "date": m["date"],
            "team": m["team"],
            "sig": m["sig"],
            "raw": raw,
            "xt": xt_val,
            "sterility": ster_val,
            "gf": gf,
            "ga": ga,
            "passed_cnt": passed,
            "is_chirva": is_ok,
            "score": round(float(step_score), 2),
        })

    return {
        "team": seq[0]["team"],
        "n": n,
        "dates": " -> ".join(m["date"] for m in seq),
        "rest_days": avg_rest_days,
        "fatigued": is_fatigued,
        "steps": step_records,
    }
def evaluate_positional_matrix(prof_a, prof_b, w):
    """Сравнение строго по хронологическим шагам (снизу вверх) + Сверка голов + Матрица 4 сценариев."""
    steps_a, steps_b = prof_a["steps"], prof_b["steps"]
    k_len = min(len(steps_a), len(steps_b))
    sub_a, sub_b = steps_a[-k_len:], steps_b[-k_len:]

    w_steps = np.linspace(0.65, 1.35, k_len)
    w_steps = w_steps / np.sum(w_steps)

    sc_a = sc_b = 0.0
    ch_a = sum(1 for s in sub_a if s["is_chirva"])
    ch_b = sum(1 for s in sub_b if s["is_chirva"])
    step_lines = []

    gf_list_a, ga_list_a = [], []
    gf_list_b, ga_list_b = [], []

    for k in range(k_len):
        sa, sb, wk = sub_a[k], sub_b[k], w_steps[k]
        sim_ab, _, _ = compute_similarity_details(sa["sig"], sb["sig"])
        sc_a += wk * sa["score"]
        sc_b += wk * sb["score"]

        sc_str_a = f" ({sa['gf']}:{sa['ga']})" if sa["gf"] >= 0 else ""
        sc_str_b = f" ({sb['gf']}:{sb['ga']})" if sb["gf"] >= 0 else ""
        if sa["gf"] >= 0:
            gf_list_a.append(sa["gf"])
            ga_list_a.append(sa["ga"])
        if sb["gf"] >= 0:
            gf_list_b.append(sb["gf"])
            ga_list_b.append(sb["ga"])

        step_lines.append(
            f"Ш{k+1} ({sa['date']}{sc_str_a} vs {sb['date']}{sc_str_b}): "
            f"А={sa['score']:.1f}[{'Ч'+str(sa['passed_cnt'])+'/3' if sa['is_chirva'] else 'С'+str(sa['passed_cnt'])+'/3'}, xT {sa['xt']}] | "
            f"Б={sb['score']:.1f}[{'Ч'+str(sb['passed_cnt'])+'/3' if sb['is_chirva'] else 'С'+str(sb['passed_cnt'])+'/3'}, xT {sb['xt']}] | Сходство {sim_ab:.0f}%"
        )

    net = round(sc_a - sc_b, 2)
    ta, tb = prof_a["team"], prof_b["team"]

    effs_a = [s["score"] for s in sub_a]
    effs_b = [s["score"] for s in sub_b]
    tr_a = round(float(np.mean(effs_a[-2:]) - np.mean(effs_a[:-2])), 1) if k_len >= 3 else 0.0
    tr_b = round(float(np.mean(effs_b[-2:]) - np.mean(effs_b[:-2])), 1) if k_len >= 3 else 0.0

    wa = lambda arr, key, d: round(float(sum(wk * s["raw"].get(key, d) for wk, s in zip(w_steps, arr))), 1)
    az_a, az_b = wa(sub_a, "att_zone_pct", 20.0), wa(sub_b, "att_zone_pct", 20.0)
    bx_a, bx_b = wa(sub_a, "box_pct", 5.0), wa(sub_b, "box_pct", 5.0)
    ln_a, ln_b = wa(sub_a, "avg_x", 52.5), wa(sub_b, "avg_x", 52.5)
    xt_a = round(float(sum(wk * s["xt"] for wk, s in zip(w_steps, sub_a))), 2)
    xt_b = round(float(sum(wk * s["xt"] for wk, s in zip(w_steps, sub_b))), 2)
    st_a = round(float(sum(wk * s["sterility"] for wk, s in zip(w_steps, sub_a))), 1)
    st_b = round(float(sum(wk * s["sterility"] for wk, s in zip(w_steps, sub_b))), 1)

    avg_gf_a = round(float(np.mean(gf_list_a)), 2) if gf_list_a else -1.0
    avg_gf_b = round(float(np.mean(gf_list_b)), 2) if gf_list_b else -1.0
    low_finishing_a = (avg_gf_a >= 0 and avg_gf_a <= 1.1 and xt_a >= 2.7)
    low_finishing_b = (avg_gf_b >= 0 and avg_gf_b <= 1.1 and xt_b >= 2.7)
    goals_note = ""
    if avg_gf_a >= 0 and avg_gf_b >= 0:
        goals_note = f" Голы/матч на шагах: {ta} {avg_gf_a} (проп. {np.mean(ga_list_a):.2f}) vs {tb} {avg_gf_b} (проп. {np.mean(ga_list_b):.2f})."

    trap_a = (ln_a >= w["trap_line"] and bx_a <= 3.8 and st_a >= 16.5 and ln_b <= w["bus_line"])
    trap_b = (ln_b >= w["trap_line"] and bx_b <= 3.8 and st_b >= 16.5 and ln_a <= w["bus_line"])

    if xt_a >= 3.6 and xt_b >= 3.6 and bx_a >= 6.0 and bx_b >= 6.0:
        tot_h = "ТБ 2.5 (высокий xT у обеих сторон)"
    elif (xt_a <= 2.3 and bx_a <= 3.2) or (xt_b <= 2.3 and bx_b <= 3.2):
        tot_h = "ТМ 2.5 (низкий xT и слабое проникновение в штрафную)"
    else:
        tot_h = "Умеренный тотал (2–3 гола)"

    sys_a = (ch_a >= (k_len + 1) // 2)
    sys_b = (ch_b >= (k_len + 1) // 2)

    if trap_a:
        sig = f"⚠️ Ловушка стерильной линии {ta} -> Х2 ({tb}) | {tot_h}"
        cmt = f"Фаворит по контратакам: {tb} (Х2) | Аутсайдер: {ta}. {ta} играет слишком высоко ({ln_a}м) со стерильным владением (инд. {st_a}).{goals_note} {tot_h}."
    elif trap_b:
        sig = f"⚠️ Ловушка стерильной линии {tb} -> 1Х ({ta}) | {tot_h}"
        cmt = f"Фаворит по контратакам: {ta} (1Х) | Аутсайдер: {tb}. {tb} задирает линию ({ln_b}м) со стерильным контролем (инд. {st_b}).{goals_note} {tot_h}."
    elif sys_a and not sys_b and net >= 3.0:
        need_hedge = (tr_a < -8.0 or prof_a["fatigued"] or low_finishing_a)
        caution = "1Х (страховка: спад/низкая реализация)" if need_hedge else "П1 / 1Х"
        sig = f"✅ Сценарий 1: Фаворит {ta} ({caution}) | {tot_h}"
        cmt = f"Фаворит: {ta} ({caution}) | Аутсайдер: {tb}. Системность: {ta} {ch_a}/{k_len} (xT {xt_a}) против слома {tb} {ch_b}/{k_len} (xT {xt_b}), Δ={net:+.2f}.{goals_note} {tot_h}."
    elif sys_b and not sys_a and net <= -3.0:
        need_hedge = (tr_b < -8.0 or prof_b["fatigued"] or low_finishing_b)
        caution = "Х2 (страховка: спад/низкая реализация)" if need_hedge else "П2 / Х2"
        sig = f"✅ Сценарий 2: Фаворит {tb} ({caution}) | {tot_h}"
        cmt = f"Фаворит: {tb} ({caution}) | Аутсайдер: {ta}. Системность: {tb} {ch_b}/{k_len} (xT {xt_b}) против слома {ta} {ch_a}/{k_len} (xT {xt_a}), Δ={net:+.2f}.{goals_note} {tot_h}."
    elif sys_a and sys_b:
        if net >= 4.5:
            caution = "1Х" if (tr_a < -8.0 or prof_a["fatigued"] or low_finishing_a) else "П1 / 1Х"
            sig = f"✅ Сценарий 3: Фаворит {ta} ({caution}) | {tot_h}"
            cmt = f"Фаворит: {ta} ({caution}) | Аутсайдер: {tb}. Обе системные ({ch_a}/{k_len} vs {ch_b}/{k_len}), {ta} выше по xT ({xt_a} vs {xt_b}, Δ={net:+.2f}).{goals_note} {tot_h}."
        elif net <= -4.5:
            caution = "Х2" if (tr_b < -8.0 or prof_b["fatigued"] or low_finishing_b) else "П2 / Х2"
            sig = f"✅ Сценарий 3: Фаворит {tb} ({caution}) | {tot_h}"
            cmt = f"Фаворит: {tb} ({caution}) | Аутсайдер: {ta}. Обе системные ({ch_a}/{k_len} vs {ch_b}/{k_len}), {tb} выше по xT ({xt_b} vs {xt_a}, Δ={net:+.2f}).{goals_note} {tot_h}."
        elif abs(net) <= 2.5 and xt_a <= 2.6 and xt_b <= 2.6:
            sig = f"🤝 Сценарий 3Н: Прямой маркер НИЧЬИ (Х) (Δ={net:+.2f}) | {tot_h}"
            cmt = f"Равны (высокая вероятность НИЧЬИ Х): обе команды системные ({ch_a}/{k_len} vs {ch_b}/{k_len}), узкий разброс Δ={net:+.2f} и низкая голевая угроза xT ({xt_a} vs {xt_b}).{goals_note} {tot_h}."
        else:
            sig = f"⏭ Сценарий 3: Равны (Δ={net:+.2f}) | {tot_h}"
            cmt = f"Команды равны: обе держат модель ({ch_a}/{k_len} vs {ch_b}/{k_len}), разница минимальна (Δ={net:+.2f}). Явного фаворита нет.{goals_note} {tot_h}."
    else:
        if abs(net) >= 8.0:
            fav = ta if net > 0 else tb
            und = tb if net > 0 else ta
            side = "1Х" if net > 0 else "Х2"
            sig = f"⚖ Сценарий 4А: Осторожный фаворит {fav} ({side}) | {tot_h}"
            cmt = f"Осторожный фаворит: {fav} ({side}) | Аутсайдер: {und}. Обе сбоят по шаблону, но {fav} имеет крупный перевес дистанции (Δ={net:+.2f}, xT {xt_a} vs {xt_b}).{goals_note} {tot_h}."
        else:
            sig = f"⛔ Сценарий 4Б: Полный пропуск (слом у обеих) | {tot_h}"
            cmt = f"Равны / Хаос: явного фаворита и аутсайдера нет ({ch_a}/{k_len} vs {ch_b}/{k_len}, Δ={net:+.2f}). Исход пропускаем.{goals_note} {tot_h}."

    return {
        "diff": net, "sig": sig, "comment": cmt, "steps_detail": " || ".join(step_lines),
        "az_a": az_a, "az_b": az_b, "bx_a": bx_a, "bx_b": bx_b,
        "xt_a": xt_a, "xt_b": xt_b, "ln_a": ln_a, "ln_b": ln_b,
        "tr_a": f"{tr_a:+.1f}", "tr_b": f"{tr_b:+.1f}",
        "stab_a": f"{ch_a}/{k_len}", "stab_b": f"{ch_b}/{k_len}",
    }
def open_self_learning_dialog(app):
    db_path = get_learning_db_path()
    win = tk.Toplevel(app.root)
    win.title("🧠 Динамическая таблица самообучения (Чирва + Самптер xT + Голы по шагам + Годик)")
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry(f"{min(1340, int(sw * 0.96))}x{min(800, int(sh * 0.90))}")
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
    tk.Label(top, text="🧠 ПОШАГОВЫЙ АНАЛИЗ (СНИЗУ ВВЕРХ) + МАТРИЦА 4 СЦЕНАРИЕВ", bg="#202225", fg="#c084fc", font=("Arial", 10, "bold")).pack(side=tk.LEFT)
    tk.Label(top, textvariable=calib_var, bg="#202225", fg="#3ba55c", font=("Arial", 9, "bold")).pack(side=tk.RIGHT)

    bar = tk.Frame(win, bg="#282b30", padx=12, pady=8)
    bar.pack(fill=tk.X)

    cols = ("dt", "ta", "tb", "sc", "chk", "idx", "sig", "cmt", "da", "db", "xt", "az", "ln")
    tf = tk.Frame(win, bg="#18191c")
    tf.pack(fill=tk.BOTH, expand=True, padx=10, pady=6)
    tree = ttk.Treeview(tf, columns=cols, show="headings", height=17)
    heads = [
        ("dt", "Дата", 80), ("ta", "Команда А", 120), ("tb", "Команда Б", 120), ("sc", "Счёт", 50),
        ("chk", "Статус / Проверка", 145), ("idx", "Δ Шагов", 65), ("sig", "Сигнал матрицы", 250),
        ("cmt", "Итоговый комментарий (Фаворит / Аутсайдер / Ничья)", 360),
        ("da", "Серия А (снизу вверх)", 150), ("db", "Серия Б (снизу вверх)", 150),
        ("xt", "xT (Чирва шаги)", 110), ("az", "ЗА / Штр %", 105), ("ln", "Линия м", 90),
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

    comment_box = tk.Text(win, height=4, bg="#202225", fg="#facc15", font=("Arial", 9, "bold"), wrap=tk.WORD, padx=10, pady=6)
    comment_box.pack(fill=tk.X, padx=10, pady=(0, 8))

    def on_select(event):
        sel = tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if idx < len(df_holder["df"]):
            r = df_holder["df"].iloc[idx]
            mdate_var.set(r.get("Дата", ""))
            score_var.set(r.get("Факт счёт", ""))
            txt = r.get("Итоговый комментарий", "")
            steps_txt = r.get("Пошаговый разбор", "")
            comment_box.delete("1.0", tk.END)
            comment_box.insert("1.0", f"{txt}\n{steps_txt}" if steps_txt else txt)

    tree.bind("<<TreeviewSelect>>", on_select)

    def refresh_view():
        _, info = recalculate_weights(df_holder["df"])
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
        main_blk = getattr(app, "main_block", None)
        cand_blks = getattr(app, "cand_blocks", [])
        cand_blk = cand_blks[0] if cand_blks else None

        slots = {"main": [], "cand_1": []}
        for sid, blk in (("main", main_blk), ("cand_1", cand_blk)):
            if blk is None:
                continue
            for item in getattr(blk, "matches_data", []):
                if not isinstance(item, dict) or item.get("sig") is None:
                    continue
                raw_s = str(item.get("date", "")).strip()
                # Автопочинка опечаток вида 19.1202026 -> 19.12.2026 или 28.112026 -> 28.11.2026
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
                    "df": item.get("df"),
                    "sig": item["sig"],
                })

        if len(slots["main"]) < 3 or len(slots["cand_1"]) < 3:
            messagebox.showwarning(
                "Недостаточно матчей",
                f"Для пошагового расчёта нужно от 3 до 5 загруженных матчей у каждой команды.\n"
                f"Сейчас готово: Команда А — {len(slots['main'])} игр, Команда Б — {len(slots['cand_1'])} игр.",
                parent=win,
            )
            return

        w, _ = recalculate_weights(df_holder["df"])
        pa = analyze_team_steps(slots["main"], w)
        pb = analyze_team_steps(slots["cand_1"], w)
        res = evaluate_positional_matrix(pa, pb, w)

        row_dict = {
            "Дата": "", "Команда А": pa["team"], "Команда Б": pb["team"], "Факт счёт": "",
            "Проверка": "⏳ Ждёт дату и счёт (не в обучении)",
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

        # Защита от дублирования: если эта пара без счёта (или с той же серией) уже есть — обновляем её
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
                df_holder["df"].at[target_idx, col_k] = val_v
            active_iid = str(target_idx)
        else:
            df_holder["df"] = pd.concat([df_holder["df"], pd.DataFrame([row_dict])], ignore_index=True).fillna("")
            active_iid = str(len(df_holder["df"]) - 1)

        save_db()
        tree.selection_set(active_iid)
        comment_box.delete("1.0", tk.END)
        comment_box.insert("1.0", f"{res['comment']}\n{res['steps_detail']}")

    def apply_score():
        sel = tree.selection()
        if not sel:
            messagebox.showwarning("Выберите матч", "Выделите строку в таблице, впишите Дату игры и Счёт.", parent=win)
            return
        dt_val = mdate_var.get().strip()
        sc = score_var.get().strip().replace("-", ":")
        if not dt_val or not re.fullmatch(r"\d+:\d+", sc):
            messagebox.showwarning("Дата и счёт", "Укажите и Дату игры (ДД.ММ.ГГГГ), и Счёт (например 2:1) — иначе игра не пойдёт в обучение.", parent=win)
            return
        idx = int(sel[0])
        df_holder["df"].at[idx, "Дата"] = dt_val
        df_holder["df"].at[idx, "Факт счёт"] = sc
        for i, r in df_holder["df"].iterrows():
            s_i = str(r.get("Факт счёт", "")).strip()
            d_i = str(r.get("Дата", "")).strip()
            sig_i = str(r.get("Сигнал модели (5 игр + Б.Г. Чирва)", ""))
            if d_i and re.fullmatch(r"\d+:\d+", s_i):
                ga, gb = [int(x) for x in s_i.split(":")]
                if "пропуск" in sig_i.lower():
                    df_holder["df"].at[i, "Проверка"] = "⏭ Отфильтрован"
                elif "НИЧЬИ (Х)" in sig_i:
                    df_holder["df"].at[i, "Проверка"] = "✅ Совпал (Ничья Х)" if ga == gb else "❌ Не совпал"
                elif (str(r.get("Команда А", "")) in sig_i and ga >= gb) or (str(r.get("Команда Б", "")) in sig_i and gb >= ga):
                    df_holder["df"].at[i, "Проверка"] = "✅ Совпал (1Х/Х2)"
                else:
                    df_holder["df"].at[i, "Проверка"] = "❌ Не совпал"
            else:
                df_holder["df"].at[i, "Проверка"] = "⏳ Ждёт дату и счёт (не в обучении)"
        save_db()

    def delete_selected():
        sel = tree.selection()
        if not sel:
            messagebox.showwarning("Выберите строку", "Выделите одну или несколько строк для удаления.", parent=win)
            return
        if not messagebox.askyesno("Удаление", f"Удалить выбранные записи ({len(sel)}) из базы и пересчитать веса?", parent=win):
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
                # Защита дробных чисел (3/4, 16.9) от автозамены на даты в Excel 2003
                if col not in ("Дата", "Команда А", "Команда Б", "Сигнал модели (5 игр + Б.Г. Чирва)", "Итоговый комментарий", "Пошаговый разбор", "Проверка"):
                    exp_df[col] = exp_df[col].apply(lambda v: f"'{v}" if re.match(r"^[+-]?\d+[./]\d+$", v.strip()) else v)
            roles = ["verdict" if "✅" in str(x) else ("team_a" if "❌" in str(x) else "norm") for x in exp_df["Проверка"]]
            save_football_reports(exp_df, sp, sheet_name="База_Обучения", row_roles=roles)
            messagebox.showinfo("Сохранено", f"База сохранена для Excel 2003:\n{sp}.xls", parent=win)
    def import_scores_from_file():
        p = filedialog.askopenfilename(
            parent=win,
            title="Выберите CSV или HTML/XLS файл с проставленными датами и счетами",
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

        # Пересчёт статусов проверки по всей базе
        for i, r in df_holder["df"].iterrows():
            s_i = str(r.get("Факт счёт", "")).strip()
            d_i = str(r.get("Дата", "")).strip()
            sig_i = str(r.get("Сигнал модели (5 игр + Б.Г. Чирва)", ""))
            if d_i and re.fullmatch(r"\d+:\d+", s_i):
                ga, gb = [int(x) for x in s_i.split(":")]
                if "пропуск" in sig_i.lower():
                    df_holder["df"].at[i, "Проверка"] = "⏭ Отфильтрован"
                elif "НИЧЬИ (Х)" in sig_i:
                    df_holder["df"].at[i, "Проверка"] = "✅ Совпал (Ничья Х)" if ga == gb else "❌ Не совпал"
                elif (str(r.get("Команда А", "")) in sig_i and ga >= gb) or (str(r.get("Команда Б", "")) in sig_i and gb >= ga):
                    df_holder["df"].at[i, "Проверка"] = "✅ Совпал (1Х/Х2)"
                else:
                    df_holder["df"].at[i, "Проверка"] = "❌ Не совпал"
            else:
                df_holder["df"].at[i, "Проверка"] = "⏳ Ждёт дату и счёт (не в обучении)"

        save_db()
        messagebox.showinfo("Импорт завершён", f"Обновлено завершённых матчей: {updated_cnt}. Веса обучения пересчитаны.", parent=win)

    tk.Button(bar, text="➕ Рассчитать текущие 2 команды", bg="#5865f2", fg="white", font=("Arial", 8, "bold"), command=add_current_from_app).pack(side=tk.LEFT, padx=(0, 8))
    tk.Label(bar, text="Дата игры:", bg="#282b30", fg="#dcddde", font=("Arial", 8)).pack(side=tk.LEFT)
    tk.Entry(bar, textvariable=mdate_var, width=10, bg="#1e2124", fg="white", insertbackground="white", exportselection=False).pack(side=tk.LEFT, padx=(3, 6))
    tk.Label(bar, text="Счёт:", bg="#282b30", fg="#dcddde", font=("Arial", 8)).pack(side=tk.LEFT)
    tk.Entry(bar, textvariable=score_var, width=6, bg="#1e2124", fg="white", insertbackground="white", exportselection=False).pack(side=tk.LEFT, padx=(3, 6))
    tk.Button(bar, text="💾 Записать дату и счёт", bg="#3ba55c", fg="white", font=("Arial", 8, "bold"), command=apply_score).pack(side=tk.LEFT, padx=3)
    tk.Button(bar, text="🗑 Удалить выбранное", bg="#ed4245", fg="white", font=("Arial", 8, "bold"), command=delete_selected).pack(side=tk.LEFT, padx=4)
    tk.Button(bar, text="📊 В Excel 2003 (.xls)", bg="#faa61a", fg="#18191c", font=("Arial", 8, "bold"), command=export_xls_db).pack(side=tk.RIGHT)
    tk.Button(bar, text="📥 Импорт счётов (CSV/XLS)", bg="#4f545c", fg="white", font=("Arial", 8, "bold"), command=import_scores_from_file).pack(side=tk.RIGHT, padx=(0, 6))

    refresh_view()
