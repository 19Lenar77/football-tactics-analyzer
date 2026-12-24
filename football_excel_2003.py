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
