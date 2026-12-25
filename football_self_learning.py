import os
import re
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from zipfile import ZipFile
import pandas as pd
from flashscore_engine import analyze_series_dynamics, build_match_signature
from football_excel_2003 import save_football_reports

def get_learning_db_path():
    if getattr(sys, "frozen", False):
        base_dir = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_dir, "football_self_learning_db.csv")

def recalculate_weights(hist_df):
    """Пересчитывает веса модели СТРОГО по строкам, где заполнены и Дата, и Факт счёт (X:Y)."""
    w = {"w_trend": 1.00, "w_stab": 0.45, "w_danger": 0.65, "trap_line": 53.8, "bus_line": 47.5}
    if hist_df is None or hist_df.empty or "Факт счёт" not in hist_df.columns:
        return w, "Базовые правила Б.Г. Чирвы (в базе 0 завершённых матчей)"

    valid_mask = (
        hist_df["Дата"].astype(str).str.strip().ne("") &
        hist_df["Факт счёт"].astype(str).str.strip().str.match(r"^\d+:\d+$")
    )
    played = hist_df[valid_mask].copy()
    n_p = len(played)
    if n_p < 3:
        return w, f"Базовые правила Б.Г. Чирвы (учтено {n_p} игр с датой и счётом — калибровка с 3 игр)"

    tr_h = st_h = dg_h = 0
    for _, r in played.iterrows():
        try:
            ga, gb = [int(x) for x in str(r["Факт счёт"]).split(":")]
            ta = float(str(r["А: Тренд посл."]).replace("%", "").replace(",", "."))
            tb = float(str(r["Б: Тренд посл."]).replace("%", "").replace(",", "."))
            sa, sb = float(str(r["А: Стаб %"]).replace(",", ".")), float(str(r["Б: Стаб %"]).replace(",", "."))
            da = float(str(r["А: ЗА<=35м %"]).replace(",", ".")) + 2.0 * float(str(r["А: Штрафная %"]).replace(",", "."))
            db = float(str(r["Б: ЗА<=35м %"]).replace(",", ".")) + 2.0 * float(str(r["Б: Штрафная %"]).replace(",", "."))
            if (ta > tb and ga >= gb) or (tb > ta and gb >= ga):
                tr_h += 1
            if (sa > sb and ga >= gb) or (sb > sa and gb >= ga):
                st_h += 1
            if (da > db and ga >= gb) or (db > da and gb >= ga):
                dg_h += 1
        except Exception:
            continue

    alpha = min(n_p / 20.0, 0.65)
    acc_tr, acc_st, acc_dg = tr_h / n_p, st_h / n_p, dg_h / n_p
    w["w_trend"] = round((1 - alpha) * 1.00 + alpha * (acc_tr * 1.6), 2)
    w["w_stab"] = round((1 - alpha) * 0.45 + alpha * (acc_st * 1.2), 2)
    w["w_danger"] = round((1 - alpha) * 0.65 + alpha * (acc_dg * 1.4), 2)
    info = (
        f"Обучено на {n_p} играх | Точность (1Х/Х2): "
        f"Тренд={acc_tr*100:.0f}% (вес {w['w_trend']}), "
        f"Стаб={acc_st*100:.0f}% (вес {w['w_stab']}), "
        f"Зоны Чирвы={acc_dg*100:.0f}% (вес {w['w_danger']})"
    )
    return w, info

def evaluate_match_prediction(pa, pb, w):
    """Расчёт прогноза по 5 играм снизу вверх и закономерностям Б.Г. Чирвы."""
    danger_a = pa["att_zone"] + 2.0 * pa["box"]
    danger_b = pb["att_zone"] + 2.0 * pb["box"]

    trap_a = (pa["line"] >= w["trap_line"] and pa["box"] <= 4.0 and (pb["line"] <= w["bus_line"] or pb["fresh_line"] <= w["bus_line"]))
    trap_b = (pb["line"] >= w["trap_line"] and pb["box"] <= 4.0 and (pa["line"] <= w["bus_line"] or pa["fresh_line"] <= w["bus_line"]))

    low_block = (
        (pb["fresh_line"] <= w["bus_line"] and pb["poss"] <= 43.0 and pa["shots"] <= 11.0 and pa["line"] < w["trap_line"]) or
        (pa["fresh_line"] <= w["bus_line"] and pa["poss"] <= 43.0 and pb["shots"] <= 11.0 and pb["line"] < w["trap_line"])
    )

    score_a = w["w_trend"] * pa["trend"] + w["w_stab"] * (pa["stab"] - 70.0) * 0.4 + w["w_danger"] * (danger_a - 25.0) * 0.25
    score_b = w["w_trend"] * pb["trend"] + w["w_stab"] * (pb["stab"] - 70.0) * 0.4 + w["w_danger"] * (danger_b - 25.0) * 0.25
    diff = round(score_a - score_b, 2)

    if (pa["att_zone"] >= 26.0 and pb["att_zone"] >= 26.0) or abs(diff) >= 8.0:
        tot_h = "ТБ 2.5 (высокая плотность в зоне атаки)"
    elif pa["att_zone"] <= 6.5 or pb["att_zone"] <= 6.5 or low_block:
        tot_h = "ТМ 2.5 (низкий блок / слабое проникновение в <=35м)"
    else:
        tot_h = "Умеренный тотал (2–3 гола)"

    if trap_a:
        sig = f"⚠️ Ловушка высокой линии {pa['team']} -> Х2 ({pb['team']}) | {tot_h}"
    elif trap_b:
        sig = f"⚠️ Ловушка высокой линии {pb['team']} -> 1Х ({pa['team']}) | {tot_h}"
    elif low_block:
        side = f"1Х ({pa['team']})" if diff >= 0 else f"Х2 ({pb['team']})"
        sig = f"Закрытый матч: {side} | {tot_h}"
    elif diff >= 1.5:
        sig = f"Перевес {pa['team']} (П1 / 1Х) | {tot_h}"
    elif diff <= -1.5:
        sig = f"Перевес {pb['team']} (П2 / Х2) | {tot_h}"
    else:
        sig = f"Равная игра (пропуск исхода) | {tot_h}"

    return diff, sig

def open_self_learning_dialog(app):

    db_path = get_learning_db_path()
    win = tk.Toplevel(app.root)
    win.title("🧠 Динамическая таблица самообучения (5 матчей снизу вверх + Б.Г. Чирва)")
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry(f"{min(1280, int(sw * 0.95))}x{min(780, int(sh * 0.88))}")
    win.configure(bg="#18191c")

    calib_var = tk.StringVar(value="")
    score_var = tk.StringVar(value="")
    mdate_var = tk.StringVar(value="")
    df_holder = {"df": pd.read_csv(db_path, sep=";", encoding="utf-8-sig", dtype=str, keep_default_na=False) if os.path.exists(db_path) else pd.DataFrame()}

    top = tk.Frame(win, bg="#202225", padx=12, pady=8)
    top.pack(fill=tk.X)
    tk.Label(top, text="🧠 ДИНАМИЧЕСКАЯ БАЗА САМООБУЧЕНИЯ (5 ИГР СНИЗУ ВВЕРХ)", bg="#202225", fg="#c084fc", font=("Arial", 11, "bold")).pack(side=tk.LEFT)
    tk.Label(top, textvariable=calib_var, bg="#202225", fg="#3ba55c", font=("Arial", 9, "bold")).pack(side=tk.RIGHT)

    bar = tk.Frame(win, bg="#282b30", padx=12, pady=8)
    bar.pack(fill=tk.X)

    cols = ("dt", "ta", "tb", "sc", "chk", "idx", "sig", "da", "db", "st", "tr", "az", "bx", "ln")
    tf = tk.Frame(win, bg="#18191c")
    tf.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)
    tree = ttk.Treeview(tf, columns=cols, show="headings", height=20)
    heads = [
        ("dt", "Дата игры", 85), ("ta", "Команда А", 125), ("tb", "Команда Б", 125), ("sc", "Счёт", 55),
        ("chk", "Статус / Проверка", 155), ("idx", "Индекс", 65), ("sig", "Сигнал модели (5 игр + Б.Г. Чирва)", 300),
        ("da", "Серия А (снизу вверх)", 160), ("db", "Серия Б (снизу вверх)", 160),
        ("st", "Стаб %", 85), ("tr", "Тренд", 95), ("az", "ЗА<=35м%", 85), ("bx", "Штр %", 80), ("ln", "Линия (свеж)", 110),
    ]
    for c, t, w in heads:
        tree.heading(c, text=t)
        tree.column(c, width=w, anchor="center" if c in ("dt", "sc", "idx", "st", "tr", "az", "bx") else "w")
    ysb = ttk.Scrollbar(tf, orient="vertical", command=tree.yview)
    xsb = ttk.Scrollbar(tf, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
    tree.grid(row=0, column=0, sticky="nsew")
    ysb.grid(row=0, column=1, sticky="ns")
    xsb.grid(row=1, column=0, sticky="ew")
    tf.rowconfigure(0, weight=1)
    tf.columnconfigure(0, weight=1)

    def on_select(event):
        sel = tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if idx < len(df_holder["df"]):
            r = df_holder["df"].iloc[idx]
            mdate_var.set(r.get("Дата", ""))
            score_var.set(r.get("Факт счёт", ""))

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
                r.get("А: Серия (снизу вверх)", ""), r.get("Б: Серия (снизу вверх)", ""),
                f"{r.get('А: Стаб %', '')} / {r.get('Б: Стаб %', '')}",
                f"{r.get('А: Тренд посл.', '')} / {r.get('Б: Тренд посл.', '')}",
                f"{r.get('А: ЗА<=35м %', '')} / {r.get('Б: ЗА<=35м %', '')}",
                f"{r.get('А: Штрафная %', '')} / {r.get('Б: Штрафная %', '')}",
                f"{r.get('А: Линия (свеж.)', '')} | {r.get('Б: Линия (свеж.)', '')}",
            ))

    def save_db():
        df_holder["df"].to_csv(db_path, index=False, sep=";", encoding="utf-8-sig")
        refresh_view()
    def add_current_from_app():
        # Собираем все реально загруженные из ZIP матчи (от 3 до 5 игр) для обеих команд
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
                dt_s = str(item.get("date", "")).strip()
                try:
                    dt_o = pd.to_datetime(dt_s, dayfirst=True)
                except Exception:
                    dt_o = pd.Timestamp.min
                slots[sid].append({
                    "dt": dt_o,
                    "date": dt_s,
                    "team": item.get("team", blk.team_name or sid),
                    "sig": item["sig"],
                })

        if len(slots["main"]) < 3 or len(slots["cand_1"]) < 3:
            messagebox.showwarning(
                "Недостаточно матчей",
                f"Для расчёта нужно минимум 3 загруженных матча (из 4 или 5) у каждой команды.\n"
                f"Сейчас готово: Команда А — {len(slots['main'])} игр, Команда Б — {len(slots['cand_1'])} игр.",
                parent=win,
            )
            return

        def prof(lst):
            # Берём все доступные (от 3 до 5) матчи строго снизу вверх (от старого к новому)
            seq = sorted(lst, key=lambda x: x["dt"])[-5:]
            stab = analyze_series_dynamics(seq)
            tr = float(seq[-1].get("trend_delta", 0.0))
            n = len(seq)
            rw = [0.65 + (0.70 * i / max(n - 1, 1)) for i in range(n)]
            s_w = sum(rw)
            rw = [x / s_w for x in rw]
            raws = [m["sig"]["raw_info"] for m in seq]
            wa = lambda k, d: round(sum(w * r.get(k, d) for w, r in zip(rw, raws)), 1)
            f2 = raws[-2:]
            fl = round(sum(r.get("avg_x", 52.5) for r in f2) / len(f2), 1)
            return {
                "team": seq[0]["team"],
                "dates": " -> ".join(m["date"] for m in seq),
                "stab": stab,
                "trend": tr,
                "poss": wa("poss", 50.0),
                "shots": wa("shots", 10.0),
                "line": wa("avg_x", 52.5),
                "fresh_line": fl,
                "att_zone": wa("att_zone_pct", 25.0),
                "box": wa("box_pct", 8.0),
                "games_used": n,
            }

        pa, pb = prof(slots["main"]), prof(slots["cand_1"])
        w, _ = recalculate_weights(df_holder["df"])
        diff, sig = evaluate_match_prediction(pa, pb, w)
        new_r = pd.DataFrame([{
            "Дата": "",
            "Команда А": pa["team"],
            "Команда Б": pb["team"],
            "Факт счёт": "",
            "Проверка": "⏳ Ждёт дату и счёт (не в обучении)",
            "Индекс А vs Б": f"{diff:+.2f}",
            "Сигнал модели (5 игр + Б.Г. Чирва)": sig,
            "Игр в серии": f"{pa['games_used']} vs {pb['games_used']}",
            "А: Серия (снизу вверх)": pa["dates"],
            "Б: Серия (снизу вверх)": pb["dates"],
            "А: Стаб %": pa["stab"],
            "Б: Стаб %": pb["stab"],
            "А: Тренд посл.": f"{pa['trend']:+.1f}%",
            "Б: Тренд посл.": f"{pb['trend']:+.1f}%",
            "А: ЗА<=35м %": pa["att_zone"],
            "Б: ЗА<=35м %": pb["att_zone"],
            "А: Штрафная %": pa["box"],
            "Б: Штрафная %": pb["box"],
            "А: Линия (свеж.)": f"{pa['line']} ({pa['fresh_line']})м",
            "Б: Линия (свеж.)": f"{pb['line']} ({pb['fresh_line']})м",
        }])
        df_holder["df"] = pd.concat([df_holder["df"], new_r], ignore_index=True)
        save_db()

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
                if "пропуск исхода" in sig_i:
                    df_holder["df"].at[i, "Проверка"] = "⏭ Пропуск (фильтр)"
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

    def import_colab_db():
        p = filedialog.askopenfilename(parent=win, title="Выберите football_self_learning_db.csv из Google Colab", filetypes=[("CSV", "*.csv")])
        if not p:
            return
        for enc in ("utf-8-sig", "cp1251", "utf-8"):
            try:
                imp = pd.read_csv(p, sep=";", encoding=enc, dtype=str, keep_default_na=False)
                df_holder["df"] = pd.concat([df_holder["df"], imp], ignore_index=True).drop_duplicates(subset=["Дата", "Команда А", "Команда Б"], keep="last").reset_index(drop=True)
                save_db()
                return
            except Exception:
                continue

    def export_xls_db():
        if df_holder["df"].empty:
            return
        sp = filedialog.asksaveasfilename(parent=win, defaultextension=".xls", initialfile="Football_Self_Learning_DB.xls", filetypes=[("Excel 2003 (*.xls)", "*.xls")])
        if sp:
            roles = ["verdict" if "✅" in str(x) else ("team_a" if "❌" in str(x) else "norm") for x in df_holder["df"]["Проверка"]]
            save_football_reports(df_holder["df"], sp, sheet_name="База_Обучения", row_roles=roles)
            messagebox.showinfo("Сохранено", f"База сохранена для Excel 2003:\n{sp}", parent=win)

    tk.Button(bar, text="➕ Рассчитать текущие 2 команды", bg="#5865f2", fg="white", font=("Arial", 8, "bold"), command=add_current_from_app).pack(side=tk.LEFT, padx=(0, 8))
    tk.Label(bar, text="Дата игры:", bg="#282b30", fg="#dcddde", font=("Arial", 8)).pack(side=tk.LEFT)
    tk.Entry(bar, textvariable=mdate_var, width=10, bg="#1e2124", fg="white", insertbackground="white").pack(side=tk.LEFT, padx=(3, 6))
    tk.Label(bar, text="Счёт:", bg="#282b30", fg="#dcddde", font=("Arial", 8)).pack(side=tk.LEFT)
    tk.Entry(bar, textvariable=score_var, width=6, bg="#1e2124", fg="white", insertbackground="white").pack(side=tk.LEFT, padx=(3, 6))
    tk.Button(bar, text="💾 Записать дату и счёт", bg="#3ba55c", fg="white", font=("Arial", 8, "bold"), command=apply_score).pack(side=tk.LEFT, padx=3)
    tk.Button(bar, text="🗑 Удалить выбранное", bg="#ed4245", fg="white", font=("Arial", 8, "bold"), command=delete_selected).pack(side=tk.LEFT, padx=4)
    tk.Button(bar, text="📂 Импорт из Colab", bg="#4f545c", fg="white", font=("Arial", 8), command=import_colab_db).pack(side=tk.LEFT, padx=3)
    tk.Button(bar, text="📊 В Excel 2003 (.xls)", bg="#faa61a", fg="#18191c", font=("Arial", 8, "bold"), command=export_xls_db).pack(side=tk.RIGHT)

    refresh_view()
