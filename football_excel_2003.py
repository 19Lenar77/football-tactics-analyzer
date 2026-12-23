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


def open_football_compare_dialog(app):
    path_a = filedialog.askopenfilename(
        title="Выберите отчёт Команды А (.csv или .xlsx)",
        filetypes=[("Отчёты анализатора", "*.csv *.xlsx"), ("CSV", "*.csv"), ("Excel", "*.xlsx")],
    )
    if not path_a:
        return
    path_b = filedialog.askopenfilename(
        title="Выберите отчёт Команды Б (.csv или .xlsx)",
        filetypes=[("Отчёты анализатора", "*.csv *.xlsx"), ("CSV", "*.csv"), ("Excel", "*.xlsx")],
    )
    if not path_b:
        return

    try:
        rep_a = app._parse_report_csv(path_a)
        rep_b = app._parse_report_csv(path_b)
    except Exception as err:
        messagebox.showerror("Ошибка чтения отчётов", str(err))
        return

    win = tk.Toplevel(app.root)
    win.title(f"Тактическое сравнение: {rep_a['team']} vs {rep_b['team']}")
    sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
    win.geometry(f"{min(1260, int(sw * 0.94))}x{min(780, int(sh * 0.88))}")
    win.configure(bg="#18191c")

    top = tk.Frame(win, bg="#202225", padx=12, pady=8)
    top.pack(fill=tk.X)
    tk.Label(
        top,
        text=f"СРАВНЕНИЕ ОТЧЁТОВ: {rep_a['team'].upper()}  vs  {rep_b['team'].upper()}",
        bg="#202225",
        fg="#faa61a",
        font=("Arial", 11, "bold"),
    ).pack(side=tk.LEFT)

    cmp_rows, cmp_roles = [], []

    def save_cmp():
        sa = re.sub(r'[<>:"/\\|?*]+', "_", rep_a["team"]).strip(" .")
        sb = re.sub(r'[<>:"/\\|?*]+', "_", rep_b["team"]).strip(" .")
        sp = filedialog.asksaveasfilename(
            parent=win,
            title="Сохранить сравнение (Excel 2003 .xls + .xlsx + .csv)",
            defaultextension=".xls",
            initialfile=f"Compare_{sa}_vs_{sb}.xls",
            filetypes=[("Excel 2003 (*.xls)", "*.xls"), ("Excel (*.xlsx)", "*.xlsx")],
        )
        if not sp:
            return
        try:
            xls_f, xlsx_f, _ = save_football_reports(pd.DataFrame(cmp_rows), sp, row_roles=cmp_roles)
            messagebox.showinfo("Сохранено", f"Файлы сохранены:\n{xls_f} (Excel 2003)\n{xlsx_f}", parent=win)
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
    tree.heading("nt", text="Фактическая статистика эталонов (с датами) / Пояснение")
    tree.column("sec", width=270, anchor="w")
    tree.column("ca", width=330, anchor="w")
    tree.column("cb", width=330, anchor="w")
    tree.column("nt", width=370, anchor="w")

    def add_row(sec, va, vb, nt="", role="norm"):
        tree.insert("", tk.END, values=(sec.replace("\n", " "), va.replace("\n", " | "), vb.replace("\n", " | "), nt.replace("\n", " | ")))
        cmp_rows.append({"Блок / Показатель": sec, f"Команда А ({rep_a['team']})": va, f"Команда Б ({rep_b['team']})": vb, "Фактическая статистика эталонов / Пояснение": nt})
        cmp_roles.append(role)

    def _find_exact_analog(rep, m_idx, tm_name, pct_val):
        candidates = []
        for an in rep["analogs"]:
            if an["team"] != tm_name:
                continue
            m_hit = re.search(rf"М{m_idx}:\s*(\d+(?:[.,]\d+)?)%", an["matches_str"])
            if m_hit:
                hit_pct = float(m_hit.group(1).replace(",", "."))
                candidates.append((abs(hit_pct - pct_val), an))
        if candidates:
            candidates.sort(key=lambda x: x[0])
            return candidates[0][1]
        return next((a for a in rep["analogs"] if a["team"] == tm_name), None)

    def _analog_fact(rep, m_idx, raw_item):
        tm_name = raw_item.split("(")[0].strip()
        pct_m = re.search(r"(\d+(?:[.,]\d+)?)%\)", raw_item)
        pct_val = float(pct_m.group(1).replace(",", ".")) if pct_m else 0.0
        pct_s = f"{pct_m.group(1)}%" if pct_m else ""
        best = _find_exact_analog(rep, m_idx, tm_name, pct_val)
        if best is None:
            return raw_item
        dt = best["date"]
        if best["poss"] is not None and best["line"] is not None:
            st = app._describe_match_style({"poss": best["poss"], "shots": best["shots"] or 0.0, "line": best["line"], "stability": best["stability"], "trend": "0.0%"})
            return f"{tm_name} ({dt} — {pct_s}): {st}"
        return f"{tm_name} ({dt} — {pct_s}): стаб. эталона {best['stability']}"

    def _expand_pairs(rep):
        m_by_idx = {m["idx"]: m for m in rep["matches"]}
        pairs = []
        for an in rep["analogs"]:
            hits = re.findall(r"М(\d+):\s*(\d+(?:[.,]\d+)?)%", an["matches_str"])
            for idx_s, pct_s in hits:
                m_idx = int(idx_s)
                m_obj = m_by_idx.get(m_idx)
                m_dt = m_obj["date"] if m_obj else ""
                pairs.append({
                    "m_idx": m_idx,
                    "m_date": m_dt,
                    "pct": float(pct_s.replace(",", ".")),
                    "pct_str": f"{pct_s}%",
                    "an": an,
                })
        pairs.sort(key=lambda p: (p["m_idx"], -p["pct"]))
        return pairs

    dates_a = " — ".join(m["date"] for m in rep_a["matches"] if m.get("date"))
    dates_b = " — ".join(m["date"] for m in rep_b["matches"] if m.get("date"))

    add_row(f"=== 1. ТРИ ПОСЛЕДНИЕ ИГРЫ: {rep_a['team'].upper()} ({dates_a}) ===", "", "", "Индивидуальный разбор и фактический стиль близких эталонов", "section")
    for m in rep_a["matches"]:
        nt = "\n".join(_analog_fact(rep_a, m["idx"], x) for x in m["matched_analogs"][:2]) if m["matched_analogs"] else f"На дату {m['date']}: аналогов >= 70% нет"
        add_row(f"{rep_a['team']} — Матч {m['idx']} ({m['date']})", app._describe_match_style(m), "—", nt, "team_a")

    add_row(f"=== 2. ТРИ ПОСЛЕДНИЕ ИГРЫ: {rep_b['team'].upper()} ({dates_b}) ===", "", "", "Индивидуальный разбор и фактический стиль близких эталонов", "section")
    for m in rep_b["matches"]:
        nt = "\n".join(_analog_fact(rep_b, m["idx"], x) for x in m["matched_analogs"][:2]) if m["matched_analogs"] else f"На дату {m['date']}: аналогов >= 70% нет"
        add_row(f"{rep_b['team']} — Матч {m['idx']} ({m['date']})", "—", app._describe_match_style(m), nt, "team_b")

    add_row("=== 3. ПОМАТЧЕВЫЕ ПАРЫ С ЭТАЛОНАМИ (1 МАТЧ ОСНОВНОЙ КОМАНДЫ ↔ 1 МАТЧ ЭТАЛОНА) ===", "", "", "Точное совпадение и фактическая статистика эталона", "section")
    pairs_a = _expand_pairs(rep_a)
    for p in pairs_a:
        an = p["an"]
        fn = f"Совпадение М{p['m_idx']} ({p['m_date']}) с {an['team']} ({an['date']}): {p['pct_str']}"
        if an["poss"] is not None and an["line"] is not None:
            fn += f" | Факт {an['team']} ({an['date']}): Владение {an['poss']:.0f}%, Удары {an['shots']:.0f}, Линия {an['line']:.1f}м"
        add_row(f"Аналог {rep_a['team']} ({p['m_date']}): {an['team']} ({an['date']})", f"Матч {p['m_idx']} ({p['m_date']}) ~ {p['pct_str']} | {app._describe_analog(an)}", "—", fn, "team_a")

    pairs_b = _expand_pairs(rep_b)
    for p in pairs_b:
        an = p["an"]
        fn = f"Совпадение М{p['m_idx']} ({p['m_date']}) с {an['team']} ({an['date']}): {p['pct_str']}"
        if an["poss"] is not None and an["line"] is not None:
            fn += f" | Факт {an['team']} ({an['date']}): Владение {an['poss']:.0f}%, Удары {an['shots']:.0f}, Линия {an['line']:.1f}м"
        add_row(f"Аналог {rep_b['team']} ({p['m_date']}): {an['team']} ({an['date']})", "—", f"Матч {p['m_idx']} ({p['m_date']}) ~ {p['pct_str']} | {app._describe_analog(an)}", fn, "team_b")

    add_row("=== 4. СВОДНЫЕ СРЕДНИЕ И ТЕКСТОВЫЙ ВЫВОД ===", "", "", f"Серия {rep_a['team']} ({dates_a}) vs {rep_b['team']} ({dates_b})", "section")
    dp, ds, dl = rep_a["avg_poss"] - rep_b["avg_poss"], rep_a["avg_shots"] - rep_b["avg_shots"], rep_a["avg_line"] - rep_b["avg_line"]
    add_row("Среднее владение мячом (%)", f"{rep_a['avg_poss']:.0f}%", f"{rep_b['avg_poss']:.0f}%", f"Перевес у {rep_a['team'] if dp >= 0 else rep_b['team']} (+{abs(dp):.0f}%)", "verdict")
    add_row("Среднее число ударов за игру", f"{rep_a['avg_shots']:.0f} уд.", f"{rep_b['avg_shots']:.0f} уд.", f"Больше бьёт {rep_a['team'] if ds >= 0 else rep_b['team']} (+{abs(ds):.0f} уд.)", "verdict")
    add_row("Средняя высота линии (м)", f"{rep_a['avg_line']:.1f} м", f"{rep_b['avg_line']:.1f} м", f"Разница высоты блока: {abs(dl):.1f} м", "verdict")
    add_row("Общая стабильность рисунка", rep_a["overall_stability"], rep_b["overall_stability"], f"Поматчевых совпадений >=70%: {len(pairs_a)} у {rep_a['team']} ({dates_a}) против {len(pairs_b)} у {rep_b['team']} ({dates_b})", "verdict")
    common = sorted({a["team"] for a in rep_a["analogs"]}.intersection({b["team"] for b in rep_b["analogs"]}))
    add_row("ВЫВОД 1: Территория и темп", f"{rep_a['team']} ({dates_a}): линия {rep_a['avg_line']:.1f}м, владение {rep_a['avg_poss']:.0f}%", f"{rep_b['team']} ({dates_b}): линия {rep_b['avg_line']:.1f}м, владение {rep_b['avg_poss']:.0f}%", "Контраст высокого прессинга против закрытого блока" if abs(dl) >= 6.0 else "Близкая высота расположения команд", "verdict")
    add_row("ВЫВОД 2: Сила подтверждённых аналогов", f"{rep_a['team']}: серий 3/3 — {sum(1 for a in rep_a['analogs'] if a['match_count'] == 3)}", f"{rep_b['team']}: серий 3/3 — {sum(1 for a in rep_b['analogs'] if a['match_count'] == 3)}", f"Общие аналоги: {', '.join(common) if common else 'пересечений нет'}", "verdict")