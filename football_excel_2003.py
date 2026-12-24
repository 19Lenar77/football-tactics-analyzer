import html
import math
import os
import re
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
import pandas as pd


def save_football_reports(df, base_path, sheet_name="Сравнение", row_roles=None):
    xls_path = base_path + ".xls"
    xlsx_path = base_path + ".xlsx"
    csv_path = base_path + ".csv"

    bg_map = {
        "section": "#334155",
        "team_a": "#FFF9DB",
        "team_b": "#EBFBEE",
        "verdict": "#E7F5FF",
    }
    out = [
        '<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:x="urn:schemas-microsoft-com:office:excel" xmlns="http://w3.org">',
        '<head><meta http-equiv="Content-Type" content="text/html; charset=utf-8">',
        "<style>",
        "table { border-collapse: collapse; font-family: Calibri, Arial, sans-serif; font-size: 10pt; }",
        "th { background-color: #1F2937; color: #FFFFFF; font-weight: bold; border: 1px solid #9CA3AF; padding: 6px 8px; text-align: center; }",
        "td { border: 1px solid #D0D7DE; padding: 5px 8px; vertical-align: middle; white-space: normal; mso-data-placement: same-cell; }",
        "</style></head><body><table><tr>",
    ]
    for col in df.columns:
        out.append(f"<th>{html.escape(str(col))}</th>")
    out.append("</tr>")

    for idx, (_, row) in enumerate(df.iterrows()):
        role = row_roles[idx] if (row_roles and idx < len(row_roles)) else "norm"
        bg = bg_map.get(role, "#FFFFFF")
        color = "#FFFFFF" if role == "section" else "#111827"
        weight = "bold" if role in ("section", "verdict") else "normal"
        out.append("<tr>")
        col_w = [250, 320, 320, 440]
        for c_i, val in enumerate(row.tolist()):
            txt = html.escape(str(val if val is not None else "")).replace("\n", "&#10;")
            w_attr = f' width="{col_w[c_i]}"' if c_i < len(col_w) else ""
            out.append(f'<td{w_attr} style="background-color:{bg}; color:{color}; font-weight:{weight};">{txt}</td>')

        out.append("</tr>")
    out.append("</table></body></html>")
    with open(xls_path, "w", encoding="utf-8-sig") as f:
        f.write("".join(out))

    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name=sheet_name)
        ws = writer.sheets[sheet_name]
        thin = Side(border_style="thin", color="D0D7DE")
        border = Border(left=thin, right=thin, top=thin, bottom=thin)
        fills = {
            "section": PatternFill("solid", fgColor="334155"),
            "team_a": PatternFill("solid", fgColor="FFF9DB"),
            "team_b": PatternFill("solid", fgColor="EBFBEE"),
            "verdict": PatternFill("solid", fgColor="E7F5FF"),
        }
        ws.freeze_panes = "A2"
        ws.row_dimensions[1].height = 28
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(row=1, column=c)
            cell.fill = PatternFill("solid", fgColor="1F2937")
            cell.font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border

        for r in range(2, ws.max_row + 1):
            role = row_roles[r - 2] if (row_roles and (r - 2) < len(row_roles)) else "norm"
            rf = fills.get(role)
            fnt = Font(name="Calibri", size=10, bold=(role in ("section", "verdict")), color=("FFFFFF" if role == "section" else "111827"))
            for c in range(1, ws.max_column + 1):
                cell = ws.cell(row=r, column=c)
                if rf:
                    cell.fill = rf
                cell.font = fnt
                cell.border = border
                cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        widths = {}
        for c in range(1, ws.max_column + 1):
            col_let = openpyxl.utils.get_column_letter(c)
            mx = len(str(ws.cell(row=1, column=c).value or "")) + 4
            for r in range(2, ws.max_row + 1):
                for line in str(ws.cell(row=r, column=c).value or "").split("\n"):
                    mx = max(mx, min(len(line) + 3, 58))
            widths[c] = max(18, min(mx, 58))
            ws.column_dimensions[col_let].width = widths[c]

        for r in range(2, ws.max_row + 1):
            role = row_roles[r - 2] if (row_roles and (r - 2) < len(row_roles)) else "norm"
            if role == "section":
                ws.row_dimensions[r].height = 24
                continue
            lines = 1
            for c in range(1, ws.max_column + 1):
                w = max(widths.get(c, 22) - 3, 12)
                val = str(ws.cell(row=r, column=c).value or "")
                lines = max(lines, sum(max(1, math.ceil(len(p) / w)) for p in val.split("\n")))
            ws.row_dimensions[r].height = max(22, lines * 15 + 6)

    df.to_csv(csv_path, index=False, sep=";", encoding="cp1251", errors="replace")
    return xls_path, xlsx_path, csv_path

def _parse_chirva_report(path):
    df = None
    for enc in ("cp1251", "utf-8-sig", "utf-8"):
        try:
            df = pd.read_csv(path, sep=";", encoding=enc, dtype=str, keep_default_na=False)
            break
        except Exception:
            continue
    if df is None or df.empty:
        raise ValueError(f"Не удалось прочитать CSV «{os.path.basename(path)}»")

    rep = {
        "team": "",
        "matches": [],
        "analogs": [],
        "avg_poss": 0.0,
        "avg_shots": 0.0,
        "avg_line": 0.0,
        "avg_att_zone": None,
        "avg_box": None,
        "avg_pps": None,
        "overall_stability": "—",
    }

    def cell(vals, i):
        return vals[i].strip() if i < len(vals) else ""

    in_sum, cur_m = False, None
    for _, row in df.iterrows():
        vals = [str(x).strip() for x in row.tolist()]
        if not any(vals):
            continue
        c0, c1, c2, c3, c4, c5, c6 = cell(vals, 0), cell(vals, 1), cell(vals, 2), cell(vals, 3), cell(vals, 4), cell(vals, 5), cell(vals, 6)
        c8, c9, c10, c11, c12, c13, c14 = cell(vals, 8), cell(vals, 9), cell(vals, 10), cell(vals, 11), cell(vals, 12), cell(vals, 13), cell(vals, 14)

        if c0.startswith("СПРАВКА"):
            continue

        if "ИТОГОВЫЙ" in c0 and c1 == "Все 3 матча":
            in_sum = True
            rep["overall_stability"] = c2
            for pat, key in ((r"Владение:\s*([\d.,]+)", "avg_poss"), (r"Удары:\s*([\d.,]+)", "avg_shots"), (r"Линия:\s*([\d.,]+)", "avg_line")):
                m = re.search(pat, c5)
                if m:
                    rep[key] = float(m.group(1).replace(",", "."))
            continue

        if "ИТОГОВЫЙ" in c0 and in_sum and c1 != "Все 3 матча":
            if not c4 or c4 == "—":
                continue
            mm = re.search(r"Совпадений:\s*(\d+)/", c8)
            rep["analogs"].append({
                "team": c4,
                "date": c1,
                "matches_str": c5,
                "match_count": int(mm.group(1)) if mm else 0,
                "total_pct": float(c9.replace(",", ".")) if c9 else 0.0,
                "hm_pct": float(c10.replace(",", ".")) if c10 else 0.0,
                "stat_pct": float(c11.replace(",", ".")) if c11 else 0.0,
                "stability": c6,
                "poss": float(c12.replace(",", ".")) if c12 and c12 != "—" else None,
                "shots": float(c13.replace(",", ".")) if c13 and c13 != "—" else None,
                "line": float(c14.replace(",", ".")) if c14 and c14 != "—" else None,
            })
            continue

        if not in_sum and "Владение:" in c4:
            if not rep["team"]:
                rep["team"] = c0
            pm = re.search(r"Владение:\s*([\d.,]+)", c4)
            sm = re.search(r"Удары:\s*([\d.,]+)", c4)
            lm = re.search(r"Линия:\s*([\d.,]+)", c4)
            azm = re.search(r"ЗА:\s*([\d.,]+)%", c4)
            bxm = re.search(r"Штр:\s*([\d.,]+)%", c4)
            ppm = re.search(r"П/У:\s*([\d.,]+)", c4)
            cur_m = {
                "idx": len(rep["matches"]) + 1,
                "date": c1,
                "stability": c2,
                "trend": c3,
                "poss": float(pm.group(1).replace(",", ".")) if pm else 0.0,
                "shots": float(sm.group(1).replace(",", ".")) if sm else 0.0,
                "line": float(lm.group(1).replace(",", ".")) if lm else 0.0,
                "att_zone": float(azm.group(1).replace(",", ".")) if azm else None,
                "box": float(bxm.group(1).replace(",", ".")) if bxm else None,
                "pps": float(ppm.group(1).replace(",", ".")) if ppm else None,
                "rest": c5,
                "matched_analogs": [],
            }
            rep["matches"].append(cur_m)
            continue

        if not in_sum and cur_m is not None and c4 and c4 != "—":
            cur_m["matched_analogs"].append(f"{c4} ({c5}: {c9}%)")

    if rep["matches"]:
        azs = [m["att_zone"] for m in rep["matches"] if m["att_zone"] is not None]
        bxs = [m["box"] for m in rep["matches"] if m["box"] is not None]
        ppss = [m["pps"] for m in rep["matches"] if m["pps"] is not None]
        if azs:
            rep["avg_att_zone"] = round(sum(azs) / len(azs), 1)
        if bxs:
            rep["avg_box"] = round(sum(bxs) / len(bxs), 1)
        if ppss:
            rep["avg_pps"] = round(sum(ppss) / len(ppss), 1)

    if not rep["team"]:
        raise ValueError("В файле не найдена основная команда.")
    return rep


def _describe_chirva_style(m):
    poss, shots, line = m["poss"], m["shots"], m["line"]
    pps, az, bx = m.get("pps"), m.get("att_zone"), m.get("box")

    if pps is not None and pps <= 28.0:
        tempo_txt = f"острый вертикальный темп ({pps:.1f} пас./удар — правило 1–5 передач Б.Г. Чирвы)"
    elif pps is not None and pps >= 52.0 and poss >= 55.0:
        tempo_txt = f"затяжной розыгрыш ({pps:.1f} пас./удар — риск стерильного контроля, по Чирве при 6+ пасах конверсия падает до 2–4%)"
    else:
        tempo_txt = f"сбалансированная доставка мяча ({pps:.1f} пас./удар)" if pps is not None else ("активный темп" if poss >= 58 and shots >= 15 else "умеренный темп контроля")

    if az is not None and bx is not None:
        if az >= 36.0 and bx >= 11.0:
            zone_txt = f"высокое давление в зоне атаки <=35м ({az:.1f}%, 3х вероятность гола) и штрафной ({bx:.1f}%, зона 85% голов)"
        elif az <= 24.0 or bx <= 6.5:
            zone_txt = f"низкое присутствие в зоне атаки <=35м ({az:.1f}%) и штрафной ({bx:.1f}%) — игра вторым номером"
        else:
            zone_txt = f"среднее давление в зоне атаки <=35м ({az:.1f}%) и штрафной ({bx:.1f}%)"
    else:
        zone_txt = "высокий прессинг в верхней трети (>55м)" if line > 55.0 else ("низкий блок от обороны (<48м)" if line < 48.0 else "позиционная игра в середине поля (48–54м)")

    extra = f" | Стаб. {m['stability']}, Тренд {m['trend']}" if m.get("stability") else ""
    return f"Владение {poss:.0f}%, Удары {shots:.0f}, Линия {line:.1f}м{extra} — {tempo_txt}; {zone_txt}."
def open_football_compare_dialog(app):
    path_a = filedialog.askopenfilename(title="Выберите отчёт Команды А (.csv)", filetypes=[("CSV", "*.csv")])
    if not path_a:
        return
    path_b = filedialog.askopenfilename(title="Выберите отчёт Команды Б (.csv)", filetypes=[("CSV", "*.csv")])
    if not path_b:
        return

    try:
        rep_a = _parse_chirva_report(path_a)
        rep_b = _parse_chirva_report(path_b)
    except Exception as err:
        messagebox.showerror("Ошибка чтения отчётов", str(err))
        return

    win = tk.Toplevel(app.root)
    win.title(f"Полный тактический отчёт (Б.Г. Чирва, Гл. II–VI): {rep_a['team']} vs {rep_b['team']}")
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry(f"{min(1260, int(sw * 0.94))}x{min(780, int(sh * 0.88))}")
    win.configure(bg="#18191c")

    top = tk.Frame(win, bg="#202225", padx=12, pady=8)
    top.pack(fill=tk.X)
    tk.Label(top, text=f"ПОЛНЫЙ ТАКТИЧЕСКИЙ ОТЧЁТ (Б.Г. ЧИРВА): {rep_a['team'].upper()}  vs  {rep_b['team'].upper()}", bg="#202225", fg="#faa61a", font=("Arial", 11, "bold")).pack(side=tk.LEFT)

    cmp_rows, cmp_roles = [], []

    def save_cmp():
        sa = re.sub(r'[<>:"/\\|?*]+', "_", rep_a["team"]).strip(" .")
        sb = re.sub(r'[<>:"/\\|?*]+', "_", rep_b["team"]).strip(" .")
        sp = filedialog.asksaveasfilename(parent=win, title="Сохранить полный отчёт (Excel 2003 .xls + .xlsx + .csv)", defaultextension=".xls", initialfile=f"Compare_{sa}_vs_{sb}.xls", filetypes=[("Excel 2003 (*.xls)", "*.xls"), ("Excel (*.xlsx)", "*.xlsx")])
        if not sp:
            return
        try:
            xls_f, xlsx_f, _ = save_football_reports(pd.DataFrame(cmp_rows), sp, row_roles=cmp_roles)
            messagebox.showinfo("Сохранено", f"Полные отчёты сохранены:\n{xls_f} (Excel 2003)\n{xlsx_f}", parent=win)
        except Exception as e:
            messagebox.showerror("Ошибка сохранения", str(e), parent=win)

    tk.Button(top, text="💾 Сохранить в Excel 2003 (.xls) и .xlsx", bg="#3ba55c", fg="white", font=("Arial", 9, "bold"), padx=12, pady=4, command=save_cmp).pack(side=tk.RIGHT)

    frame = tk.Frame(win, bg="#282b30")
    frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
    tree = ttk.Treeview(frame, columns=("sec", "ca", "cb", "nt"), show="headings", height=24)
    vsb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    hsb = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
    tree.grid(row=0, column=0, sticky="nsew")
    vsb.grid(row=0, column=1, sticky="ns")
    hsb.grid(row=1, column=0, sticky="ew")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)

    tree.heading("sec", text="Блок / Показатель (с датами матчей)")
    tree.heading("ca", text=f"Команда А: {rep_a['team']}")
    tree.heading("cb", text=f"Команда Б: {rep_b['team']}")
    tree.heading("nt", text="Фактическая статистика эталонов по Б.Г. Чирве (с датами)")
    tree.column("sec", width=270, anchor="w")
    tree.column("ca", width=330, anchor="w")
    tree.column("cb", width=330, anchor="w")
    tree.column("nt", width=390, anchor="w")

    def add_row(sec, va, vb, nt="", role="norm"):
        tree.insert("", tk.END, values=(sec.replace("\n", " "), va.replace("\n", " | "), vb.replace("\n", " | "), nt.replace("\n", " | ")))
        cmp_rows.append({"Блок / Показатель": sec, f"Команда А ({rep_a['team']})": va, f"Команда Б ({rep_b['team']})": vb, "Фактическая статистика эталонов / Пояснение": nt})
        cmp_roles.append(role)

    def _find_exact_analog(rep, m_idx, tm_name, pct_val):
        cands = []
        for an in rep["analogs"]:
            if an["team"] != tm_name:
                continue
            mh = re.search(rf"М{m_idx}:\s*(\d+(?:[.,]\d+)?)%", an["matches_str"])
            if mh:
                hp = float(mh.group(1).replace(",", "."))
                cands.append((abs(hp - pct_val), an))
        if cands:
            cands.sort(key=lambda x: x[0])
            return cands[0][1]
        return next((a for a in rep["analogs"] if a["team"] == tm_name), None)

    def _analog_fact(rep, m_idx, raw_item):
        tm_name = raw_item.split("(")[0].strip()
        pm = re.search(r"(\d+(?:[.,]\d+)?)%\)", raw_item)
        pval = float(pm.group(1).replace(",", ".")) if pm else 0.0
        ps = f"{pm.group(1)}%" if pm else ""
        best = _find_exact_analog(rep, m_idx, tm_name, pval)
        if best is None:
            return raw_item
        dt = best["date"]
        if best["poss"] is not None and best["line"] is not None:
            st = _describe_chirva_style({"poss": best["poss"], "shots": best["shots"] or 0.0, "line": best["line"], "stability": best["stability"], "trend": "0.0%"})
            return f"{tm_name} ({dt} — {ps}): {st}"
        return f"{tm_name} ({dt} — {ps}): Карты {best['hm_pct']:.1f}%, Стат {best['stat_pct']:.1f}%"

    def _expand_pairs(rep):
        m_map = {m["idx"]: m for m in rep["matches"]}
        pairs = []
        for an in rep["analogs"]:
            hits = re.findall(r"М(\d+):\s*(\d+(?:[.,]\d+)?)%", an["matches_str"])
            for idx_s, pct_s in hits:
                mi = int(idx_s)
                mo = m_map.get(mi)
                pairs.append({"m_idx": mi, "m_date": mo["date"] if mo else "", "pct": float(pct_s.replace(",", ".")), "pct_str": f"{pct_s}%", "an": an})
        pairs.sort(key=lambda p: (p["m_idx"], -p["pct"]))
        return pairs

    def _trend_num(m):
        try:
            return float(str(m.get("trend", "0")).replace("%", "").replace(",", ".").strip())
        except Exception:
            return 0.0
    dates_a = " — ".join(m["date"] for m in rep_a["matches"] if m.get("date"))
    dates_b = " — ".join(m["date"] for m in rep_b["matches"] if m.get("date"))

    add_row(f"=== 1. ТРИ ПОСЛЕДНИЕ ИГРЫ: {rep_a['team'].upper()} ({dates_a}) ===", "", "", "Разбор по Б.Г. Чирве и фактический стиль близких эталонов", "section")
    for m in rep_a["matches"]:
        nt = "\n".join(_analog_fact(rep_a, m["idx"], x) for x in m["matched_analogs"][:2]) if m["matched_analogs"] else f"На дату {m['date']}: аналогов >= 70% нет"
        add_row(f"{rep_a['team']} — Матч {m['idx']} ({m['date']})", _describe_chirva_style(m), "—", nt, "team_a")

    add_row(f"=== 2. ТРИ ПОСЛЕДНИЕ ИГРЫ: {rep_b['team'].upper()} ({dates_b}) ===", "", "", "Разбор по Б.Г. Чирве и фактический стиль близких эталонов", "section")
    for m in rep_b["matches"]:
        nt = "\n".join(_analog_fact(rep_b, m["idx"], x) for x in m["matched_analogs"][:2]) if m["matched_analogs"] else f"На дату {m['date']}: аналогов >= 70% нет"
        add_row(f"{rep_b['team']} — Матч {m['idx']} ({m['date']})", "—", _describe_chirva_style(m), nt, "team_b")

    add_row("=== 3. ПОМАТЧЕВЫЕ ПАРЫ С ЭТАЛОНАМИ (1 МАТЧ ОСНОВНОЙ КОМАНДЫ ↔ 1 МАТЧ ЭТАЛОНА) ===", "", "", "Точное совпадение и фактическая статистика эталона", "section")
    pairs_a = _expand_pairs(rep_a)
    for p in pairs_a:
        an = p["an"]
        nat = "схожесть по картам зон" if an["hm_pct"] >= an["stat_pct"] else "схожесть по метрикам опасности Чирвы"
        fn = f"Совпадение М{p['m_idx']} ({p['m_date']}) с {an['team']} ({an['date']}): {p['pct_str']} ({nat})"
        if an["poss"] is not None and an["line"] is not None:
            fn += f" | Факт {an['team']} ({an['date']}): Влад {an['poss']:.0f}%, Уд {an['shots']:.0f}, Линия {an['line']:.1f}м"
        add_row(f"Аналог {rep_a['team']} ({p['m_date']}): {an['team']} ({an['date']})", f"Матч {p['m_idx']} ({p['m_date']}) ~ {p['pct_str']} | Карты {an['hm_pct']:.1f}%, Стат {an['stat_pct']:.1f}%", "—", fn, "team_a")

    pairs_b = _expand_pairs(rep_b)
    for p in pairs_b:
        an = p["an"]
        nat = "схожесть по картам зон" if an["hm_pct"] >= an["stat_pct"] else "схожесть по метрикам опасности Чирвы"
        fn = f"Совпадение М{p['m_idx']} ({p['m_date']}) с {an['team']} ({an['date']}): {p['pct_str']} ({nat})"
        if an["poss"] is not None and an["line"] is not None:
            fn += f" | Факт {an['team']} ({an['date']}): Влад {an['poss']:.0f}%, Уд {an['shots']:.0f}, Линия {an['line']:.1f}м"
        add_row(f"Аналог {rep_b['team']} ({p['m_date']}): {an['team']} ({an['date']})", "—", f"Матч {p['m_idx']} ({p['m_date']}) ~ {p['pct_str']} | Карты {an['hm_pct']:.1f}%, Стат {an['stat_pct']:.1f}%", fn, "team_b")

    add_row("=== 4. ИТОГОВЫЕ СРЕДНИЕ, ТРЕНД ФОРМЫ И ВЫВОДЫ ПО Б.Г. ЧИРВЕ (ГЛ. II, V, VI) ===", "", "", f"Серия {rep_a['team']} ({dates_a}) vs {rep_b['team']} ({dates_b})", "section")
    dp, ds, dl = rep_a["avg_poss"] - rep_b["avg_poss"], rep_a["avg_shots"] - rep_b["avg_shots"], rep_a["avg_line"] - rep_b["avg_line"]
    tr_a = _trend_num(rep_a["matches"][0]) if rep_a["matches"] else 0.0
    tr_b = _trend_num(rep_b["matches"][0]) if rep_b["matches"] else 0.0
    tr_a_str = " -> ".join(f"М{m['idx']}:{m.get('trend', '0.0%')}" for m in rep_a["matches"])
    tr_b_str = " -> ".join(f"М{m['idx']}:{m.get('trend', '0.0%')}" for m in rep_b["matches"])

    add_row("Среднее владение мячом (%)", f"{rep_a['avg_poss']:.0f}%", f"{rep_b['avg_poss']:.0f}%", f"Перевес по контролю мяча у {rep_a['team'] if dp >= 0 else rep_b['team']} (+{abs(dp):.0f}%)", "verdict")
    add_row("Среднее число ударов за игру", f"{rep_a['avg_shots']:.1f} уд.", f"{rep_b['avg_shots']:.1f} уд.", f"Больше бьёт по воротам {rep_a['team'] if ds >= 0 else rep_b['team']} (+{abs(ds):.1f} уд.) | Прим. Чирвы (табл. 29): важна доля ударов из штрафной", "verdict")
    if rep_a["avg_pps"] is not None and rep_b["avg_pps"] is not None:
        add_row("Вертикальность (пасов на 1 удар, правило 1–5 пасов)", f"{rep_a['avg_pps']:.1f} пас./уд.", f"{rep_b['avg_pps']:.1f} пас./уд.", f"Острее и вертикальнее доставляет мяч {rep_a['team'] if rep_a['avg_pps'] <= rep_b['avg_pps'] else rep_b['team']} (меньше пасов до удара = выше конверсия по Чирве)", "verdict")
    if rep_a["avg_att_zone"] is not None and rep_b["avg_att_zone"] is not None:
        add_row("Давление в зоне атаки <=35м (3х вероятность гола)", f"{rep_a['avg_att_zone']:.1f}%", f"{rep_b['avg_att_zone']:.1f}%", f"Разница давления в верхней трети: {rep_a['avg_att_zone'] - rep_b['avg_att_zone']:+.1f}% (табл. 6 и табл. 32 Б.Г. Чирвы)", "verdict")
        add_row("Плотность в штрафной площади (зона 85% голов)", f"{rep_a['avg_box']:.1f}%", f"{rep_b['avg_box']:.1f}%", f"Разница проникновений в штрафную: {rep_a['avg_box'] - rep_b['avg_box']:+.1f}% (главный критерий класса по табл. 31–32)", "verdict")
    add_row("Средняя высота линии (м)", f"{rep_a['avg_line']:.1f} м", f"{rep_b['avg_line']:.1f} м", f"Разница высоты блока: {abs(dl):.1f} м", "verdict")
    add_row("Общая стабильность рисунка", rep_a["overall_stability"], rep_b["overall_stability"], f"Поматчевых совпадений >=70%: {len(pairs_a)} у {rep_a['team']} ({dates_a}) против {len(pairs_b)} у {rep_b['team']} ({dates_b})", "verdict")
    add_row("Динамика формы (тренд последнего матча Δ%)", f"Последний матч (М1): {tr_a:+.1f}% ({tr_a_str})", f"Последний матч (М1): {tr_b:+.1f}% ({tr_b_str})", f"Лучший импульс формы перед игрой у {rep_a['team'] if tr_a >= tr_b else rep_b['team']} (разница тренда М1: {tr_a - tr_b:+.1f}%)", "verdict")

    # Сценарный анализ по Главам V и VI Б.Г. Чирвы
    low_block_clinch = (rep_b["avg_line"] < 46.5 and rep_b["avg_poss"] <= 43.0 and rep_a["avg_shots"] <= 11.0 and rep_a["avg_line"] <= 52.0) or (rep_a["avg_line"] < 46.5 and rep_a["avg_poss"] <= 43.0 and rep_b["avg_shots"] <= 11.0 and rep_b["avg_line"] <= 52.0)
    if low_block_clinch:
        scen_txt = "Риск закрытого низового сценария (ТМ / 0:0): компактный низкий блок (<46.5м, снижение пропущенных голов на 50% по табл. 25 Чирвы) против позиционного центра без давления в зоне <=35м"
    elif abs(dl) >= 6.0:
        scen_txt = "Контраст высокого прессинга (<=35м от ворот) против низкого оборонительного блока"
    else:
        scen_txt = "Близкая высота расположения команд на поле; исход решат эффективность в штрафной (табл. 31) и стандарты (30% голов)"

    common = sorted({a["team"] for a in rep_a["analogs"]}.intersection({b["team"] for b in rep_b["analogs"]}))
    common_txt = ", ".join(common) if common else "пересечений нет (разные модели игры)"
    ser3_a = sum(1 for a in rep_a["analogs"] if a["match_count"] == 3)
    ser3_b = sum(1 for a in rep_b["analogs"] if a["match_count"] == 3)
    add_row("ВЫВОД 1 (Гл. V Чирвы): Территория и сценарий игры", f"{rep_a['team']} ({dates_a}): линия {rep_a['avg_line']:.1f}м, владение {rep_a['avg_poss']:.0f}%", f"{rep_b['team']} ({dates_b}): линия {rep_b['avg_line']:.1f}м, владение {rep_b['avg_poss']:.0f}%", scen_txt, "verdict")
    add_row("ВЫВОД 2 (Гл. VI Чирвы): Сила эталонов и тренд перед матчем", f"{rep_a['team']}: серий 3/3 — {ser3_a} (пар: {len(pairs_a)}), тренд М1: {tr_a:+.1f}%", f"{rep_b['team']}: серий 3/3 — {ser3_b} (пар: {len(pairs_b)}), тренд М1: {tr_b:+.1f}%", f"Общие аналоги: {common_txt}", "verdict")
import sys
from zipfile import ZipFile
from flashscore_engine import analyze_series_dynamics, build_match_signature

def _get_learning_db_path():
    if getattr(sys, "frozen", False):
        base_dir = os.path.dirname(os.path.abspath(sys.executable))
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_dir, "football_self_learning_db.csv")

def _recalc_weights_from_df(hist_df):
    w = {"w_trend": 1.00, "w_stab": 0.45, "w_danger": 0.65, "trap_line": 53.8, "bus_line": 47.5}
    if hist_df is None or hist_df.empty or "Факт счёт" not in hist_df.columns:
        return w, "Базовые правила Б.Г. Чирвы (в базе 0 сыгранных матчей)"

    played = hist_df[hist_df["Факт счёт"].astype(str).str.contains(":", na=False)].copy()
    n_p = len(played)
    if n_p < 3:
        return w, f"Базовые правила Б.Г. Чирвы (в базе {n_p} игр — калибровка начнётся с 3 игр)"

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
    info = f"Обучено на {n_p} играх | Точность (1Х/Х2): Тренд={acc_tr*100:.0f}% (вес {w['w_trend']}), Стаб={acc_st*100:.0f}% (вес {w['w_stab']}), Зоны Чирвы={acc_dg*100:.0f}% (вес {w['w_danger']})"
    return w, info

def _eval_prediction_row(pa, pb, w, score=""):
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

    chk = "Ожидает счёт"
    if ":" in str(score):
        ga, gb = [int(x) for x in str(score).split(":")]
        if "пропуск исхода" in sig:
            chk = "⏭ Пропуск (фильтр)"
        elif (pa["team"] in sig and ga >= gb) or (pb["team"] in sig and gb >= ga):
            chk = "✅ Совпал (1Х/Х2)"
        else:
            chk = "❌ Не совпал"
    return diff, sig, chk
def open_self_learning_dialog(app):
    db_path = _get_learning_db_path()
    win = tk.Toplevel(app.root)
    win.title("🧠 Самообучающаяся модель прогнозирования (5 матчей снизу вверх + Б.Г. Чирва)")
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry(f"{min(1280, int(sw * 0.95))}x{min(780, int(sh * 0.88))}")
    win.configure(bg="#18191c")

    calib_var = tk.StringVar(value="")
    score_var = tk.StringVar(value="")
    mdate_var = tk.StringVar(value=pd.Timestamp.now().strftime("%d.%m.%Y"))
    df_holder = {"df": pd.read_csv(db_path, sep=";", encoding="utf-8-sig", dtype=str, keep_default_na=False) if os.path.exists(db_path) else pd.DataFrame()}

    top = tk.Frame(win, bg="#202225", padx=12, pady=8)
    top.pack(fill=tk.X)
    tk.Label(top, text="🧠 БАЗА САМООБУЧЕНИЯ (5 ИГР СНИЗУ ВВЕРХ)", bg="#202225", fg="#c084fc", font=("Arial", 11, "bold")).pack(side=tk.LEFT)
    tk.Label(top, textvariable=calib_var, bg="#202225", fg="#3ba55c", font=("Arial", 9, "bold")).pack(side=tk.RIGHT)

    bar = tk.Frame(win, bg="#282b30", padx=12, pady=8)
    bar.pack(fill=tk.X)

    cols = ("dt", "ta", "tb", "sc", "chk", "idx", "sig", "da", "db", "st", "tr", "az", "bx", "ln")
    tree = ttk.Treeview(win, columns=cols, show="headings", height=20)
    heads = [
        ("dt", "Дата", 85), ("ta", "Команда А", 125), ("tb", "Команда Б", 125), ("sc", "Счёт", 55),
        ("chk", "Проверка", 115), ("idx", "Индекс", 65), ("sig", "Сигнал модели (5 игр + Б.Г. Чирва)", 310),
        ("da", "Серия А (снизу вверх)", 160), ("db", "Серия Б (снизу вверх)", 160),
        ("st", "Стаб %", 85), ("tr", "Тренд", 95), ("az", "ЗА<=35м%", 85), ("bx", "Штр %", 80), ("ln", "Линия (свеж)", 110),
    ]
    for c, t, w in heads:
        tree.heading(c, text=t)
        tree.column(c, width=w, anchor="center" if c in ("dt", "sc", "idx", "st", "tr", "az", "bx") else "w")

    tf = tk.Frame(win, bg="#18191c")
    tf.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)
    tree.pack(in_=tf, side=tk.LEFT, fill=tk.BOTH, expand=True)
    ysb = ttk.Scrollbar(tf, orient="vertical", command=tree.yview)
    ysb.pack(side=tk.RIGHT, fill=tk.Y)
    tree.configure(yscrollcommand=ysb.set)

    def refresh_view():
        w, info = _recalc_weights_from_df(df_holder["df"])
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
    def load_zip_pair():
        zp = filedialog.askopenfilename(parent=win, title="Выберите analyzed_results.zip (5 игр Команды А + 5 игр Команды Б)", filetypes=[("ZIP", "*.zip")])
        if not zp:
            return
        slots = {"main": [], "cand_1": []}
        with ZipFile(zp) as zf:
            for fn in zf.namelist():
                m = re.fullmatch(r"(?:.*/)?(main|cand_1)_([1-5])\.csv", fn, flags=re.I)
                if not m:
                    continue
                sid = m.group(1).lower()
                df_m = pd.read_csv(zf.open(fn), sep=";")
                if len(df_m) < 5:
                    continue
                tm = str(df_m["team"].dropna().iloc[0]).strip() if "team" in df_m.columns else sid
                dt_s = str(df_m["date"].dropna().iloc[0]).strip() if "date" in df_m.columns else ""
                try:
                    dt_o = pd.to_datetime(dt_s, dayfirst=True)
                except Exception:
                    dt_o = pd.Timestamp.min
                slots[sid].append({"dt": dt_o, "date": dt_s, "team": tm, "df": df_m, "sig": build_match_signature(df_m)})

        if len(slots["main"]) < 2 or len(slots["cand_1"]) < 2:
            messagebox.showwarning("Недостаточно данных", "В ZIP должны быть матчи основной команды (main_1..5) и соперника (cand_1_1..5).", parent=win)
            return

        def prof(lst):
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
            return {"team": seq[0]["team"], "dates": " -> ".join(m["date"] for m in seq), "stab": stab, "trend": tr, "poss": wa("poss", 50.0), "shots": wa("shots", 10.0), "line": wa("avg_x", 52.5), "fresh_line": fl, "att_zone": wa("att_zone_pct", 25.0), "box": wa("box_pct", 8.0), "games_used": n}

        pa, pb = prof(slots["main"]), prof(slots["cand_1"])
        w, _ = _recalc_weights_from_df(df_holder["df"])
        diff, sig, chk = _eval_prediction_row(pa, pb, w, "")
        new_r = pd.DataFrame([{
            "Дата": mdate_var.get().strip(), "Команда А": pa["team"], "Команда Б": pb["team"], "Факт счёт": "",
            "Проверка": chk, "Индекс А vs Б": f"{diff:+.2f}", "Сигнал модели (5 игр + Б.Г. Чирва)": sig,
            "Игр в серии": f"{pa['games_used']} vs {pb['games_used']}", "А: Серия (снизу вверх)": pa["dates"], "Б: Серия (снизу вверх)": pb["dates"],
            "А: Стаб %": pa["stab"], "Б: Стаб %": pb["stab"], "А: Тренд посл.": f"{pa['trend']:+.1f}%", "Б: Тренд посл.": f"{pb['trend']:+.1f}%",
            "А: ЗА<=35м %": pa["att_zone"], "Б: ЗА<=35м %": pb["att_zone"], "А: Штрафная %": pa["box"], "Б: Штрафная %": pb["box"],
            "А: Линия (свеж.)": f"{pa['line']} ({pa['fresh_line']})м", "Б: Линия (свеж.)": f"{pb['line']} ({pb['fresh_line']})м",
        }])
        df_holder["df"] = pd.concat([df_holder["df"], new_r], ignore_index=True)
        save_db()

    def apply_score():
        sel = tree.selection()
        if not sel:
            messagebox.showwarning("Выберите матч", "Выделите строку матча в таблице и введите счёт (например 2:1).", parent=win)
            return
        sc = score_var.get().strip().replace("-", ":")
        if not re.fullmatch(r"\d+:\d+", sc):
            messagebox.showwarning("Формат счёта", "Введите счёт в формате 2:1 или 0:0.", parent=win)
            return
        idx = int(sel[0])
        df_holder["df"].at[idx, "Факт счёт"] = sc
        for i, r in df_holder["df"].iterrows():
            s_i = str(r.get("Факт счёт", ""))
            sig_i = str(r.get("Сигнал модели (5 игр + Б.Г. Чирва)", ""))
            if ":" in s_i:
                ga, gb = [int(x) for x in s_i.split(":")]
                if "пропуск исхода" in sig_i:
                    df_holder["df"].at[i, "Проверка"] = "⏭ Пропуск (фильтр)"
                elif (str(r.get("Команда А", "")) in sig_i and ga >= gb) or (str(r.get("Команда Б", "")) in sig_i and gb >= ga):
                    df_holder["df"].at[i, "Проверка"] = "✅ Совпал (1Х/Х2)"
                else:
                    df_holder["df"].at[i, "Проверка"] = "❌ Не совпал"
        save_db()

    def delete_selected():
        sel = tree.selection()
        if not sel:
            messagebox.showwarning("Выберите строку", "Выделите одну или несколько строк для удаления.", parent=win)
            return
        if not messagebox.askyesno("Удаление", f"Удалить выбранные записи ({len(sel)}) из базы обучения и пересчитать веса?", parent=win):
            return
        drop_idxs = [int(x) for x in sel]
        df_holder["df"] = df_holder["df"].drop(index=drop_idxs).reset_index(drop=True)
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

    tk.Label(bar, text="Дата матча:", bg="#282b30", fg="#dcddde", font=("Arial", 8)).pack(side=tk.LEFT)
    tk.Entry(bar, textvariable=mdate_var, width=10, bg="#1e2124", fg="white", insertbackground="white").pack(side=tk.LEFT, padx=(4, 8))
    tk.Button(bar, text="📥 Загрузить ZIP (5+5 игр)", bg="#5865f2", fg="white", font=("Arial", 8, "bold"), command=load_zip_pair).pack(side=tk.LEFT, padx=3)
    tk.Label(bar, text="Счёт:", bg="#282b30", fg="#dcddde", font=("Arial", 8)).pack(side=tk.LEFT, padx=(8, 2))
    tk.Entry(bar, textvariable=score_var, width=6, bg="#1e2124", fg="white", insertbackground="white").pack(side=tk.LEFT)
    tk.Button(bar, text="💾 Записать счёт", bg="#3ba55c", fg="white", font=("Arial", 8, "bold"), command=apply_score).pack(side=tk.LEFT, padx=4)
    tk.Button(bar, text="🗑 Удалить выбранное", bg="#ed4245", fg="white", font=("Arial", 8, "bold"), command=delete_selected).pack(side=tk.LEFT, padx=4)
    tk.Button(bar, text="📂 Импорт из Colab", bg="#4f545c", fg="white", font=("Arial", 8), command=import_colab_db).pack(side=tk.LEFT, padx=3)
    tk.Button(bar, text="📊 В Excel 2003 (.xls)", bg="#faa61a", fg="#18191c", font=("Arial", 8, "bold"), command=export_xls_db).pack(side=tk.RIGHT)

    refresh_view()
