import html
import math
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
import pandas as pd

def save_football_reports(df, base_path, sheet_name="Сравнение", row_roles=None):
    """Сохраняет отчёт сразу в Excel 2003 (.xls), современный Excel (.xlsx) и CSV (cp1251)."""
    xls_path = base_path + ".xls"
    xlsx_path = base_path + ".xlsx"
    csv_path = base_path + ".csv"

    # 1. Формат Excel 2003 (.xls через HTML-таблицу с сохранением цветов и переноса строк)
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
        for val in row.tolist():
            txt = html.escape(str(val if val is not None else "")).replace("\n", "<br>")
            out.append(f'<td style="background-color:{bg}; color:{color}; font-weight:{weight};">{txt}</td>')
        out.append("</tr>")
    out.append("</table></body></html>")
    with open(xls_path, "w", encoding="utf-8-sig") as f:
        f.write("".join(out))

    # 2. Современный Excel (.xlsx) с автоподбором ширины столбцов и высоты строк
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

    # 3. CSV для резервной совместимости
    df.to_csv(csv_path, index=False, sep=";", encoding="cp1251", errors="replace")
    return xls_path, xlsx_path, csv_path
