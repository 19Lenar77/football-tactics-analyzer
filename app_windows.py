from collections import Counter
from io import BytesIO
import json
import os
import re
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from zipfile import BadZipFile, ZipFile

from flashscore_engine import (
    analyze_series_dynamics,
    build_match_signature,
    compute_series_stability,
    compute_similarity,
    compute_similarity_details,
    parse_flashscore_url,
)
import matplotlib

matplotlib.use("TkAgg")
import matplotlib.patches as patches
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd


class TeamBlockWidget(tk.LabelFrame):

    def __init__(self, parent, title, accent_color, status_callback, slot_id):
        super().__init__(
            parent,
            text=f" {title} ",
            bg="#282b30",
            fg=accent_color,
            font=("Arial", 9, "bold"),
            padx=6,
            pady=4,
        )
        self.status_callback = status_callback
        self.slot_id = slot_id
        self.team_name = ""
        self.matches_data = []
        self.stability_score = 100.0

        tk.Label(
            self,
            text="Вставьте 3 ссылки с Flashscore:",
            bg="#282b30",
            fg="#dcddde",
            font=("Arial", 8),
        ).pack(anchor="w")

        self.urls_text = tk.Text(
            self,
            height=3,
            width=48,
            bg="#1e2124",
            fg="white",
            insertbackground="white",
            font=("Consolas", 8),
        )
        self.urls_text.pack(fill=tk.X, pady=3)
        self.urls_text.bind("<Control-Cyrillic_em>", self._paste_text)
        self.urls_text.bind("<Button-3>", self._show_context_menu)

        btn_row = tk.Frame(self, bg="#282b30")
        btn_row.pack(fill=tk.X, pady=2)
        self.btn_load = tk.Button(
            btn_row,
            text="Распознать 3 ссылки",
            bg="#3ba55c",
            fg="white",
            font=("Arial", 8, "bold"),
            command=self.start_load,
        )
        self.btn_load.pack(side=tk.LEFT)
        tk.Button(
            btn_row,
            text="Очистить",
            bg="#4f545c",
            fg="white",
            font=("Arial", 8),
            command=self.clear_all,
        ).pack(side=tk.LEFT, padx=5)

        self.lbl_detected = tk.Label(
            btn_row,
            text="Команда: не определена",
            bg="#282b30",
            fg="#faa61a",
            font=("Arial", 8, "bold"),
        )
        self.lbl_detected.pack(side=tk.RIGHT)

        self.tree = ttk.Treeview(
            self, columns=("team", "date", "data"), show="headings", height=3
        )
        self.tree.heading("team", text="Команда")
        self.tree.heading("date", text="Дата матча")
        self.tree.heading("data", text="Данные")
        self.tree.column("team", width=170, anchor="w")
        self.tree.column("date", width=100, anchor="center")
        self.tree.column("data", width=105, anchor="center")
        self.tree.pack(fill=tk.X, pady=(4, 2))
        self.tree.bind("<Double-1>", self._on_date_double_click)

    def _paste_text(self, event=None):
        try:
            self.urls_text.insert(tk.INSERT, self.clipboard_get())
        except tk.TclError:
            pass
        return "break"

    def _show_context_menu(self, event):
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Вставить", command=self._paste_text)
        menu.add_command(label="Очистить", command=self.clear_all)
        menu.tk_popup(event.x_root, event.y_root)
        menu.grab_release()

    def _on_date_double_click(self, event):
        if self.tree.identify("region", event.x, event.y) != "cell":
            return
        if self.tree.identify_column(event.x) != "#2":
            return
        item = self.tree.identify_row(event.y)
        if not item:
            return
        bbox = self.tree.bbox(item, "#2")
        if not bbox:
            return
        x, y, width, height = bbox
        values = self.tree.item(item, "values")
        current_date = str(values[1]) if len(values) > 1 else ""

        editor = tk.Entry(
            self.tree,
            justify="center",
            bg="#1e2124",
            fg="white",
            insertbackground="white",
            relief=tk.SOLID,
            bd=1,
        )
        editor.insert(0, current_date)
        editor.select_range(0, tk.END)
        editor.place(x=x, y=y, width=width, height=height)
        editor.focus_set()

        state = {"done": False}

        def commit(_event=None):
            if state["done"]:
                return
            state["done"] = True
            new_date = editor.get().strip()
            try:
                editor.destroy()
            except tk.TclError:
                pass
            if new_date and new_date != current_date:
                try:
                    vals = list(self.tree.item(item, "values"))
                    vals[1] = new_date
                    self.tree.item(item, values=vals)
                    idx = self.tree.index(item)
                    if 0 <= idx < len(self.matches_data):
                        self.matches_data[idx]["date"] = new_date
                except tk.TclError:
                    pass

        def cancel(_event=None):
            if state["done"]:
                return
            state["done"] = True
            try:
                editor.destroy()
            except tk.TclError:
                pass

        editor.bind("<Return>", commit)
        editor.bind("<FocusOut>", commit)
        editor.bind("<Escape>", cancel)

    def update_stability(self):
        sigs_count = sum(
            1 for m in self.matches_data if m.get("sig") is not None
        )
        if sigs_count >= 2:
            self.stability_score = analyze_series_dynamics(
                self.matches_data
            )
            if self.team_name:
                self.lbl_detected.config(
                    text=(
                        f"Команда: {self.team_name} | "
                        f"Стабильность (3 игры): {self.stability_score}%"
                    ),
                    fg="#3ba55c",
                )

    def _render_matches(self):
        for item in self.tree.get_children():
            self.tree.delete(item)
        for match in self.matches_data:
            self.tree.insert(
                "",
                tk.END,
                values=(
                    match.get("team", ""),
                    match.get("date", ""),
                    "Готово (ZIP)"
                    if match.get("sig") is not None
                    else "Ожидает Colab",
                ),
            )
        self.update_stability()

    def clear_all(self):
        self.urls_text.delete("1.0", tk.END)
        self.team_name = ""
        self.matches_data = []
        self.stability_score = 100.0
        self.lbl_detected.config(text="Команда: не определена", fg="#faa61a")
        self._render_matches()

    def start_load(self):
        raw = self.urls_text.get("1.0", tk.END).strip()
        links = re.findall(r"https?://[^\s]+", raw)
        if len(links) != 3:
            messagebox.showwarning(
                "Нужно 3 ссылки",
                f"Вставьте ровно 3 ссылки на матчи с Flashscore "
                f"(распознано: {len(links)}).",
            )
            return

        self.btn_load.config(state=tk.DISABLED)
        self.status_callback(
            "Распознаём команды и даты по ссылкам Flashscore..."
        )
        threading.Thread(target=self._worker, args=(links,), daemon=True).start()

    def _worker(self, links):
        try:
            parsed = [parse_flashscore_url(link) for link in links]
            counts = Counter(
                team for home, away, _ in parsed for team in (home, away)
            )
            main_team, frequency = counts.most_common(1)[0]
            if frequency < 2:
                raise ValueError(
                    "Не найдена общая команда, повторяющаяся в трех ссылках."
                )

            matches = []
            for link, (home, away, date) in zip(links, parsed):
                opponent = away if home == main_team else home
                matches.append({
                    "team": main_team,
                    "opponent": opponent,
                    "date": date,
                    "url": link,
                    "df": None,
                    "sig": None,
                })
            self.after(0, lambda: self._on_success(main_team, matches))
        except Exception as error:
            self.after(0, lambda err=str(error): self._on_error(err))

    def _on_success(self, main_team, matches):
        self.team_name = main_team
        self.matches_data = matches
        self.lbl_detected.config(text=f"Команда: {main_team}", fg="#3ba55c")
        self._render_matches()
        self.btn_load.config(state=tk.NORMAL)
        self.status_callback(
            f"Распознаны 3 матча для «{main_team}». "
            f"Данные ожидают импорта из Colab."
        )

    def _on_error(self, error_message):
        self.btn_load.config(state=tk.NORMAL)
        self.status_callback("Ошибка распознавания ссылок.")
        messagebox.showerror("Ошибка", error_message)


class FootballTacticsApp:

    def __init__(self, root):
        self.root = root
        self.root.title("FOOTBALL TACTICS ANALYZER — Сравнение по 3 матчам")
        self.root.geometry("1220x780")
        self.root.configure(bg="#18191c")
        self.status_var = tk.StringVar(
            value="Готов к работе. Вставьте 3 ссылки Flashscore на вкладке 1."
        )
        self.export_rows = []
        self.pair_lookup = {}
        self._build_ui()

    def _build_ui(self):
        header = tk.Frame(self.root, bg="#202225", pady=6, padx=12)
        header.pack(fill=tk.X)
        tk.Label(
            header,
            text="FOOTBALL TACTICS ANALYZER",
            bg="#202225",
            fg="white",
            font=("Arial", 14, "bold"),
        ).pack(side=tk.LEFT)
        tk.Label(
            header,
            textvariable=self.status_var,
            bg="#202225",
            fg="#faa61a",
            font=("Arial", 9),
        ).pack(side=tk.RIGHT)

        toolbar = tk.Frame(self.root, bg="#202225", padx=12, pady=4)
        toolbar.pack(fill=tk.X)
        tk.Button(
            toolbar,
            text="1. Экспортировать задание для Colab (JSON)",
            command=self.export_colab_task,
        ).pack(side=tk.LEFT, padx=(0, 6))
        tk.Button(
            toolbar,
            text="2. Загрузить результаты из Colab (ZIP)",
            command=self.import_colab_zip,
        ).pack(side=tk.LEFT, padx=6)
        tk.Button(
            toolbar,
            text="🔄 Сбросить всё",
            bg="#4f545c",
            fg="white",
            command=self.reset_all,
        ).pack(side=tk.RIGHT)

        style = ttk.Style()
        style.theme_use("clam")
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)

        tab1 = tk.Frame(self.notebook, bg="#1e2124", padx=15, pady=15)
        self.notebook.add(tab1, text=" 1. Основная команда ")
        self.main_block = TeamBlockWidget(
            tab1,
            "ОСНОВНАЯ КОМАНДА (3 матча)",
            "#ff6b6b",
            self.status_var.set,
            "main",
        )
        self.main_block.pack(fill=tk.X, pady=5)

        tab2 = tk.Frame(self.notebook, bg="#1e2124", padx=10, pady=10)
        self.notebook.add(tab2, text=" 2. Пять кандидатов ")
        grid_frame = tk.Frame(tab2, bg="#1e2124")
        grid_frame.pack(fill=tk.BOTH, expand=True)
        self.cand_blocks = []
        for index in range(5):
            row, column = divmod(index, 2)
            block = TeamBlockWidget(
                grid_frame,
                f"Кандидат {index + 1}",
                "#4dabf7",
                self.status_var.set,
                f"cand_{index + 1}",
            )
            block.grid(row=row, column=column, padx=6, pady=4, sticky="nsew")
            self.cand_blocks.append(block)
        grid_frame.columnconfigure(0, weight=1)
        grid_frame.columnconfigure(1, weight=1)

        tab3 = tk.Frame(self.notebook, bg="#1e2124", padx=10, pady=10)
        self.notebook.add(tab3, text=" 3. ТОП-3 и отчет ")
        ctrl_bar = tk.Frame(tab3, bg="#1e2124")
        ctrl_bar.pack(fill=tk.X, pady=(0, 8))
        tk.Button(
            ctrl_bar,
            text="▶ ЗАПУСТИТЬ СРАВНЕНИЕ (ТОП-3)",
            bg="#5865f2",
            fg="white",
            font=("Arial", 10, "bold"),
            padx=14,
            pady=6,
            command=self.run_comparison,
        ).pack(side=tk.LEFT)
        self.btn_export = tk.Button(
            ctrl_bar,
            text="💾 Экспортировать Excel, CSV и PNG",
            bg="#3ba55c",
            fg="white",
            font=("Arial", 9, "bold"),
            padx=12,
            pady=6,
            state=tk.DISABLED,
            command=self.export_results,
        )
        self.btn_export.pack(side=tk.LEFT, padx=10)

        left_results = tk.Frame(tab3, bg="#282b30")
        left_results.pack(fill=tk.BOTH, expand=True)
        columns = (
            "main_team",
            "main_date",
            "comp_team",
            "comp_date",
            "hm_pct",
            "stat_pct",
            "stability",
        )
        self.res_tree = ttk.Treeview(
            left_results, columns=columns, show="headings", height=16
        )
        self.res_tree.heading(
            "main_team", text="Основная команда / Схожесть"
        )
        self.res_tree.heading("main_date", text="Дата матча (Осн.)")
        self.res_tree.heading("comp_team", text="Команда сравнения")
        self.res_tree.heading("comp_date", text="Дата матча (Сравн.)")
        self.res_tree.heading("hm_pct", text="Карты (%)")
        self.res_tree.heading("stat_pct", text="Статистика (%)")
        self.res_tree.heading("stability", text="Стабильность (3 игры)")
        self.res_tree.column("main_team", width=240, anchor="w")
        self.res_tree.column("main_date", width=110, anchor="center")
        self.res_tree.column("comp_team", width=200, anchor="w")
        self.res_tree.column("comp_date", width=110, anchor="center")
        self.res_tree.column("hm_pct", width=100, anchor="center")
        self.res_tree.column("stat_pct", width=110, anchor="center")
        self.res_tree.column("stability", width=150, anchor="center")
        self.res_tree.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        memo_text = (
            "СПРАВКА: Линия < 48 м — игра от обороны (низкий блок, контратаки, «автобус»)\n"
            "СПРАВКА: Линия 48–54 м — сбалансированная, позиционная игра в середине поля\n"
            "СПРАВКА: Линия > 55 м — высокая линия обороны и активный прессинг на чужой половине"
        )
        self.memo_label = tk.Label(
            left_results,
            text=memo_text,
            justify=tk.LEFT,
            bg="#282b30",
            fg="#b9bbbe",
            font=("Arial", 8),
        )
        self.memo_label.pack(side=tk.BOTTOM, fill=tk.X, padx=6, pady=(0, 4))

        # Скрытый Figure используется только для экспорта PNG-отчёта.
        self.fig, self.ax = plt.subplots(
            figsize=(5.2, 4.2), facecolor="#1e2124"
        )
        self._draw_empty_pitch(
            "Выберите подстроку для просмотра тепловой карты"
        )

    def _draw_empty_pitch(self, title):
        self.ax.clear()
        self.ax.set_xlim(0, 105)
        self.ax.set_ylim(0, 68)
        self.ax.set_facecolor("#24292e")
        self.ax.add_patch(
            patches.Rectangle(
                (0, 0),
                105,
                68,
                linewidth=1.3,
                edgecolor="#c7d5cc",
                facecolor="none",
            )
        )
        self.ax.plot([52.5, 52.5], [0, 68], color="#c7d5cc", linewidth=1.0)
        self.ax.add_patch(
            patches.Circle(
                (52.5, 34),
                9.15,
                linewidth=1.0,
                edgecolor="#c7d5cc",
                facecolor="none",
            )
        )
        self.ax.set_xticks([])
        self.ax.set_yticks([])
        self.ax.set_title(title, color="white", fontsize=9)

    def export_colab_task(self):
        if len(self.main_block.matches_data) != 3:
            messagebox.showwarning(
                "Нет основной команды",
                "Сначала распознайте 3 ссылки основной команды.",
            )
            return
        candidate_blocks = [
            block for block in self.cand_blocks if block.matches_data
        ]
        if not candidate_blocks:
            messagebox.showwarning(
                "Нет кандидатов",
                "Распознайте 3 ссылки хотя бы одного кандидата.",
            )
            return

        matches = []
        for block in [self.main_block, *candidate_blocks]:
            for match_index, match in enumerate(block.matches_data, 1):
                matches.append({
                    "slot_id": block.slot_id,
                    "match_idx": match_index,
                    "team": match["team"],
                    "opponent": match["opponent"],
                    "date": match["date"],
                    "url": match["url"],
                })

        output_path = filedialog.asksaveasfilename(
            title="Сохранить задание для Colab",
            defaultextension=".json",
            initialfile="task_for_colab.json",
            filetypes=[("JSON files", "*.json")],
        )
        if not output_path:
            return
        with open(output_path, "w", encoding="utf-8") as output_file:
            json.dump(
                {"matches": matches}, output_file, ensure_ascii=False, indent=2
            )
        self.status_var.set(f"Задание Colab сохранено: {output_path}")
        messagebox.showinfo(
            "Сохранено", f"Файл задания сохранён:\n{output_path}"
        )

    def import_colab_zip(self):
        zip_path = filedialog.askopenfilename(
            title="Выберите ZIP с результатами Colab",
            filetypes=[("ZIP archive", "*.zip")],
        )
        if not zip_path:
            return
        try:
            self._load_colab_zip(zip_path)
        except (
            OSError,
            ValueError,
            KeyError,
            BadZipFile,
            pd.errors.ParserError,
            pd.errors.EmptyDataError,
        ) as error:
            messagebox.showerror("Ошибка импорта ZIP", str(error))
            self.status_var.set("Не удалось загрузить результаты Colab.")

    def _load_colab_zip(self, zip_path):
        with ZipFile(zip_path) as archive:
            names = archive.namelist()
            manifest = {}
            manifest_name = next(
                (
                    name
                    for name in names
                    if os.path.basename(name) == "manifest.json"
                ),
                None,
            )
            if manifest_name:
                manifest = json.loads(
                    archive.read(manifest_name).decode("utf-8")
                )
            manifest_matches = (
                manifest.get("matches", [])
                if isinstance(manifest, dict)
                else []
            )
            indexed_metadata = {}
            for item in manifest_matches:
                if isinstance(item, dict) and item.get("slot_id") is not None:
                    indexed_metadata[
                        (str(item["slot_id"]), int(item.get("match_idx", 0)))
                    ] = item

            csv_files = []
            for name in names:
                match = re.fullmatch(
                    r"(?:.*/)?(main|cand_[1-5])_([1-3])\.csv",
                    name,
                    flags=re.IGNORECASE,
                )
                if match:
                    csv_files.append(
                        (name, match.group(1).lower(), int(match.group(2)))
                    )
            if not csv_files:
                raise ValueError(
                    "В ZIP не найдены файлы main_1.csv или cand_1_2.csv."
                )

            block_by_slot = {"main": self.main_block}
            block_by_slot.update(
                {block.slot_id: block for block in self.cand_blocks}
            )
            imported = 0
            for filename, slot_id, match_index in csv_files:
                block = block_by_slot[slot_id]
                metadata = indexed_metadata.get((slot_id, match_index), {})
                existing = (
                    block.matches_data[match_index - 1]
                    if len(block.matches_data) >= match_index
                    else {}
                )
                with archive.open(filename) as csv_file:
                    df = pd.read_csv(csv_file, sep=";")
                required = {"position", "field_x", "field_y"}
                missing = required.difference(df.columns)
                if missing:
                    raise ValueError(
                        f"{filename}: отсутствуют обязательные столбцы "
                        f"{', '.join(sorted(missing))}."
                    )
                csv_teams = []
                if "team" in df:
                    csv_teams = [
                        str(team)
                        for team in df["team"].dropna().unique()
                        if str(team).strip()
                    ]
                team_name = metadata.get(
                    "team",
                    existing.get(
                        "team",
                        block.team_name
                        or (csv_teams[0] if csv_teams else ""),
                    ),
                )
                opponent_name = metadata.get(
                    "opponent",
                    existing.get(
                        "opponent",
                        next(
                            (
                                team
                                for team in csv_teams
                                if team != team_name
                            ),
                            "",
                        ),
                    ),
                )
                date_column = next(
                    (
                        column
                        for column in ("date", "match_date")
                        if column in df
                    ),
                    None,
                )
                csv_date = (
                    str(df[date_column].dropna().iloc[0])
                    if date_column
                    and not df[date_column].dropna().empty
                    else ""
                )
                match_data = {
                    "team": team_name,
                    "opponent": opponent_name,
                    "date": metadata.get(
                        "date", existing.get("date", csv_date)
                    ),
                    "url": metadata.get("url", existing.get("url", "")),
                    "df": df,
                    "sig": build_match_signature(df),
                }
                while len(block.matches_data) < match_index:
                    block.matches_data.append({})
                block.matches_data[match_index - 1] = match_data
                if match_data["team"]:
                    block.team_name = match_data["team"]
                    block.lbl_detected.config(
                        text=f"Команда: {block.team_name}", fg="#3ba55c"
                    )
                imported += 1

            for block in block_by_slot.values():
                block._render_matches()
        self.status_var.set(f"Импортировано CSV из Colab: {imported}.")

    def run_comparison(self):
        if len(self.main_block.matches_data) < 3 or any(
            match.get("sig") is None
            for match in self.main_block.matches_data[:3]
        ):
            messagebox.showwarning(
                "Нет данных",
                "Загрузите 3 матча основной команды из ZIP Colab.",
            )
            return

        self.main_block.update_stability()
        for blk in self.cand_blocks:
            blk.update_stability()

        candidate_matches = [
            match
            for blk in self.cand_blocks
            for match in blk.matches_data
            if match.get("sig") is not None
        ]
        if not candidate_matches:
            messagebox.showwarning(
                "Нет кандидатов",
                "Загрузите данные хотя бы одного кандидата из ZIP Colab.",
            )
            return

        for item in self.res_tree.get_children():
            self.res_tree.delete(item)
        self.export_rows = []
        self.pair_lookup = {}

        for match_index, main_match in enumerate(
            self.main_block.matches_data[:3], 1
        ):
            raw_info = (main_match.get("sig") or {}).get(
                "raw_info", {}
            ) or {}
            poss = raw_info.get("poss") or 0
            shots = raw_info.get("shots") or 0
            avg_x = raw_info.get("avg_x") or 0
            team_summary = (
                f"Влад:{poss:.0f}% | Уд:{shots} | Линия:{avg_x}м"
            )

            main_stability_display = (
                f"{main_match.get('match_stability', 100.0)}% "
                f"({main_match.get('trend_delta', 0.0):+.1f}%)"
            )
            comp_date_display = ""
            if main_match.get("rest_days") is not None:
                comp_date_display = (
                    f"отдых {main_match['rest_days']}д"
                )

            parent_id = self.res_tree.insert(
                "",
                tk.END,
                open=True,
                values=(
                    f"{main_match['team']} (Матч {match_index})",
                    main_match["date"],
                    team_summary,
                    comp_date_display,
                    "",
                    "",
                    main_stability_display,
                ),
            )

            # Главная сводная строка матча основной команды.
            # Добавляется перед подстроками ТОП-3, чтобы в выгрузку
            # (Excel 2003 / CSV cp1251) попадала собственная статистика
            # основной команды: Влад / Уд / Линия, дни отдыха,
            # стабильность и тренд матча.
            self.export_rows.append({
                "Основная команда": main_match["team"],
                "Дата матча (Основная)": main_match["date"],
                "Стабильность матча (Основная)": (
                    f"{main_match.get('match_stability', 100.0)}%"
                ),
                "Тренд (Основная)": (
                    f"{main_match.get('trend_delta', 0.0):+.1f}%"
                ),
                "Команда сравнения": team_summary,
                "Дата матча (Сравнение)": comp_date_display,
                "Стабильность матча (Сравнение)": "",
                "Тренд (Сравнение)": "",
                "Место в ТОП-3": "—",
                "Соответствие (%)": "",
                "Карты (%)": "",
                "Статистика (%)": "",
            })

            scored = sorted(
                (
                    (
                        *compute_similarity_details(
                            main_match["sig"],
                            candidate["sig"],
                            main_match.get("match_stability", 100.0),
                            candidate.get("match_stability", 100.0),
                            main_match.get("trend_delta", 0.0),
                            candidate.get("trend_delta", 0.0),
                        ),
                        candidate,
                    )
                    for candidate in candidate_matches
                ),
                key=lambda pair: pair[0],
                reverse=True,
            )
            for rank, (
                total_pct,
                hm_pct,
                stat_pct,
                candidate,
            ) in enumerate(scored[:3], 1):
                cand_stability_display = (
                    f"{candidate.get('match_stability', 100.0)}% "
                    f"({candidate.get('trend_delta', 0.0):+.1f}%)"
                )
                row_id = self.res_tree.insert(
                    parent_id,
                    tk.END,
                    values=(
                        f"↳ #{rank}: {total_pct}%",
                        main_match["date"],
                        candidate["team"],
                        candidate["date"],
                        f"{hm_pct}%",
                        f"{stat_pct}%",
                        cand_stability_display,
                    ),
                )
                self.pair_lookup[row_id] = (
                    main_match,
                    candidate,
                    total_pct,
                )
                self.export_rows.append({
                    "Основная команда": main_match["team"],
                    "Дата матча (Основная)": main_match["date"],
                    "Стабильность матча (Основная)": (
                        f"{main_match.get('match_stability', 100.0)}%"
                    ),
                    "Тренд (Основная)": (
                        f"{main_match.get('trend_delta', 0.0):+.1f}%"
                    ),
                    "Команда сравнения": candidate["team"],
                    "Дата матча (Сравнение)": candidate["date"],
                    "Стабильность матча (Сравнение)": (
                        f"{candidate.get('match_stability', 100.0)}%"
                    ),
                    "Тренд (Сравнение)": (
                        f"{candidate.get('trend_delta', 0.0):+.1f}%"
                    ),
                    "Место в ТОП-3": rank,
                    "Соответствие (%)": total_pct,
                    "Карты (%)": hm_pct,
                    "Статистика (%)": stat_pct,
                })

        # Четвёртый раскрытый раздел: итоговый сводный рейтинг по серии
        # из 3 матчей. Для каждого кандидата (сгруппированного по имени
        # команды) берётся лучший итоговый балл в каждом из 3 матчей
        # основной команды, затем эти 3 балла усредняются.
        main_stats_raws = [
            (match.get("sig") or {}).get("raw_info", {}) or {}
            for match in self.main_block.matches_data[:3]
            if match.get("sig") is not None
        ]
        if main_stats_raws:
            m_poss = (
                sum(r.get("poss", 0) or 0 for r in main_stats_raws)
                / len(main_stats_raws)
            )
            m_shots = (
                sum(r.get("shots", 0) or 0 for r in main_stats_raws)
                / len(main_stats_raws)
            )
            m_line = (
                sum(r.get("avg_x", 0) or 0 for r in main_stats_raws)
                / len(main_stats_raws)
            )
        else:
            m_poss = 0.0
            m_shots = 0.0
            m_line = 0.0
        main_summary_text = (
            f"Осн: Вл:{m_poss:.0f}%|"
            f"Уд:{m_shots:.0f}|"
            f"Л:{m_line:.1f}м"
        )

        parent_sum = self.res_tree.insert(
            "",
            tk.END,
            open=True,
            values=(
                "🏆 ИТОГОВЫЙ СВОДНЫЙ РЕЙТИНГ",
                "Все 3 матча",
                "— Среднее по серии —",
                main_summary_text,
                "",
                "",
                f"{self.main_block.stability_score}%",
            ),
        )
        self.export_rows.append({
            "Основная команда": "🏆 ИТОГОВЫЙ СВОДНЫЙ РЕЙТИНГ",
            "Дата матча (Основная)": "Все 3 матча",
            "Стабильность матча (Основная)": (
                f"{self.main_block.stability_score}%"
            ),
            "Тренд (Основная)": "",
            "Команда сравнения": "— Среднее по серии —",
            "Дата матча (Сравнение)": main_summary_text,
            "Стабильность матча (Сравнение)": "",
            "Тренд (Сравнение)": "",
            "Место в ТОП-3": "—",
            "Соответствие (%)": "",
            "Карты (%)": "",
            "Статистика (%)": "",
        })

        # Группировка кандидатов по имени команды.
        candidate_groups = {}
        for blk in self.cand_blocks:
            cand_name = blk.team_name
            if not cand_name:
                continue
            cand_matches = [
                m for m in blk.matches_data if m.get("sig") is not None
            ]
            if not cand_matches:
                continue
            if cand_name not in candidate_groups:
                candidate_groups[cand_name] = {
                    "matches": list(cand_matches),
                    "stability": blk.stability_score,
                }
            else:
                candidate_groups[cand_name]["matches"].extend(cand_matches)

        summary_list = []
        for cand_name, group in candidate_groups.items():
            cand_matches = group["matches"]
            best_totals = []
            best_hms = []
            best_stats = []
            best_match_for_candidate = None
            best_total_for_candidate = -1.0
            for main_match in self.main_block.matches_data[:3]:
                best_total = None
                best_hm = 0.0
                best_stat = 0.0
                best_cand_match_for_main = None
                for cand_match in cand_matches:
                    total_pct, hm_pct, stat_pct = compute_similarity_details(
                        main_match["sig"],
                        cand_match["sig"],
                        main_match.get("match_stability", 100.0),
                        cand_match.get("match_stability", 100.0),
                        main_match.get("trend_delta", 0.0),
                        cand_match.get("trend_delta", 0.0),
                    )
                    if best_total is None or total_pct > best_total:
                        best_total = total_pct
                        best_hm = hm_pct
                        best_stat = stat_pct
                        best_cand_match_for_main = cand_match
                if best_total is not None:
                    best_totals.append(best_total)
                    best_hms.append(best_hm)
                    best_stats.append(best_stat)
                    if best_total > best_total_for_candidate:
                        best_total_for_candidate = best_total
                        best_match_for_candidate = best_cand_match_for_main
            if not best_totals:
                continue
            n = len(best_totals)
            avg_total = sum(best_totals) / n
            avg_hm = sum(best_hms) / n
            avg_stat = sum(best_stats) / n

            cand_stats_raws = [
                (match.get("sig") or {}).get("raw_info", {}) or {}
                for match in cand_matches
                if match.get("sig") is not None
            ]
            if cand_stats_raws:
                avg_poss = (
                    sum(r.get("poss", 0) or 0 for r in cand_stats_raws)
                    / len(cand_stats_raws)
                )
                avg_shots = (
                    sum(r.get("shots", 0) or 0 for r in cand_stats_raws)
                    / len(cand_stats_raws)
                )
                avg_line = (
                    sum(r.get("avg_x", 0) or 0 for r in cand_stats_raws)
                    / len(cand_stats_raws)
                )
            else:
                avg_poss = 0.0
                avg_shots = 0.0
                avg_line = 0.0

            summary_list.append({
                "name": cand_name,
                "avg_total": avg_total,
                "avg_hm": avg_hm,
                "avg_stat": avg_stat,
                "stability": group["stability"],
                "avg_poss": avg_poss,
                "avg_shots": avg_shots,
                "avg_line": avg_line,
                "best_match": best_match_for_candidate,
            })

        summary_list.sort(key=lambda x: x["avg_total"], reverse=True)

        # Взаимная стабильность лучших матчей ТОП-3 кандидатов.
        top3_for_cross = summary_list[:3]
        cross_sigs = [
            item["best_match"]["sig"]
            for item in top3_for_cross
            if item.get("best_match")
            and item["best_match"].get("sig") is not None
        ]
        if len(cross_sigs) >= 3:
            cross_stab = compute_series_stability(cross_sigs[:3])
        else:
            cross_stab = 0.0

        for rank, cand in enumerate(summary_list, 1):
            cand_series_stab = cand["stability"]
            cand_stats_text = (
                f"Вл:{cand['avg_poss']:.0f}%|"
                f"Уд:{cand['avg_shots']:.0f}|"
                f"Л:{cand['avg_line']:.1f}м"
            )
            self.res_tree.insert(
                parent_sum,
                tk.END,
                values=(
                    f"   ↳ #{rank}: Сводный {cand['avg_total']:.1f}%",
                    "3 матча",
                    cand["name"],
                    cand_stats_text,
                    f"{cand['avg_hm']:.1f}%",
                    f"{cand['avg_stat']:.1f}%",
                    f"{cand_series_stab:.1f}%",
                ),
            )
            self.export_rows.append({
                "Основная команда": "🏆 ИТОГОВЫЙ СВОДНЫЙ РЕЙТИНГ",
                "Дата матча (Основная)": "Все 3 матча",
                "Стабильность матча (Основная)": (
                    f"{self.main_block.stability_score}%"
                ),
                "Тренд (Основная)": "",
                "Команда сравнения": cand["name"],
                "Дата матча (Сравнение)": cand_stats_text,
                "Стабильность матча (Сравнение)": (
                    f"{cand_series_stab:.1f}%"
                ),
                "Тренд (Сравнение)": "",
                "Место в ТОП-3": rank,
                "Соответствие (%)": round(cand["avg_total"], 1),
                "Карты (%)": round(cand["avg_hm"], 1),
                "Статистика (%)": round(cand["avg_stat"], 1),
            })

        # Информационная строка проверки взаимной схожести ТОП-3.
        self.res_tree.insert(
            parent_sum,
            tk.END,
            values=(
                "   ⚡ Взаимная схожесть ТОП-3",
                "Проверка",
                "Согласованность лидеров",
                "между собой",
                "",
                "",
                f"{cross_stab:.1f}%",
            ),
        )
        self.export_rows.append({
            "Основная команда": "   ⚡ Взаимная схожесть ТОП-3",
            "Дата матча (Основная)": "Проверка",
            "Стабильность матча (Основная)": "",
            "Тренд (Основная)": "",
            "Команда сравнения": "Согласованность лидеров",
            "Дата матча (Сравнение)": "между собой",
            "Стабильность матча (Сравнение)": f"{cross_stab:.1f}%",
            "Тренд (Сравнение)": "",
            "Место в ТОП-3": "—",
            "Соответствие (%)": "",
            "Карты (%)": "",
            "Статистика (%)": "",
        })

        # Справочные строки по высоте линии обороны.
        for memo_text in (
            "СПРАВКА: Линия < 48 м — игра от обороны (низкий блок, контратаки, «автобус»)",
            "СПРАВКА: Линия 48–54 м — сбалансированная, позиционная игра в середине поля",
            "СПРАВКА: Линия > 55 м — высокая линия обороны и активный прессинг на чужой половине",
        ):
            self.export_rows.append({
                "Основная команда": memo_text,
                "Дата матча (Основная)": "",
                "Стабильность матча (Основная)": "",
                "Тренд (Основная)": "",
                "Команда сравнения": "",
                "Дата матча (Сравнение)": "",
                "Стабильность матча (Сравнение)": "",
                "Тренд (Сравнение)": "",
                "Место в ТОП-3": "",
                "Соответствие (%)": "",
                "Карты (%)": "",
                "Статистика (%)": "",
            })

        self.btn_export.config(state=tk.NORMAL)
        self.status_var.set(
            "Сравнение завершено. Выведены ТОП-3 для каждого матча "
            "и итоговый сводный рейтинг."
        )

    def _draw_match_overlay(self, main_match, candidate, percentage):
        self._draw_empty_pitch(
            f"{main_match['team']} ({main_match['date']}) vs "
            f"{candidate['team']} ({candidate['date']}) | {percentage}%"
        )
        for df, cmap, filled in (
            (main_match["df"], "Reds", True),
            (candidate["df"], "Blues", False),
        ):
            if df.empty:
                continue
            heat, x_edges, y_edges = np.histogram2d(
                df["field_x"],
                df["field_y"],
                bins=[24, 16],
                range=[[0, 105], [0, 68]],
            )
            if not np.any(heat):
                continue
            if filled:
                self.ax.imshow(
                    np.ma.masked_where(heat.T <= 0, heat.T),
                    origin="lower",
                    extent=[
                        x_edges[0],
                        x_edges[-1],
                        y_edges[0],
                        y_edges[-1],
                    ],
                    cmap=cmap,
                    alpha=0.55,
                    aspect="auto",
                    interpolation="bilinear",
                )
            elif np.count_nonzero(heat) > 1 and heat.max() > heat.min():
                x_centers = (x_edges[:-1] + x_edges[1:]) / 2
                y_centers = (y_edges[:-1] + y_edges[1:]) / 2
                levels = np.unique(
                    np.percentile(heat[heat > 0], [50, 75, 90])
                )
                levels = levels[
                    (levels > 0) & (levels < heat.max())
                ]
                if not len(levels):
                    levels = None
                self.ax.contour(
                    x_centers,
                    y_centers,
                    heat.T,
                    levels=levels,
                    cmap=cmap,
                    linewidths=1.5,
                )
            else:
                y_index, x_index = np.argwhere(heat > 0)[0]
                self.ax.scatter(
                    (x_edges[x_index] + x_edges[x_index + 1]) / 2,
                    (y_edges[y_index] + y_edges[y_index + 1]) / 2,
                    color="blue",
                    s=30,
                )

    def export_results(self):
        if not self.export_rows:
            return
        first_main = self.main_block.matches_data[0]
        safe_team = re.sub(
            r'[<>:"/\\|?*]+', "_", first_main["team"]
        ).strip(" .")
        safe_date = re.sub(
            r'[<>:"/\\|?*]+', "_", first_main["date"]
        ).strip(" .")
        base_name = f"TOP3_{safe_team}_{safe_date}"

        xlsx_path = filedialog.asksaveasfilename(
            title="Сохранить Excel-отчёт",
            defaultextension=".xlsx",
            initialfile=f"{base_name}.xlsx",
            filetypes=[("Excel files", "*.xlsx")],
        )
        if not xlsx_path:
            return

        df_out = pd.DataFrame(self.export_rows)
        try:
            df_out.to_excel(xlsx_path, index=False)
        except ImportError as error:
            messagebox.showerror(
                "Не удалось сохранить Excel",
                f"Для экспорта XLSX нужен openpyxl: {error}",
            )
            return

        output_dir = os.path.dirname(xlsx_path) or "."
        stem = os.path.splitext(os.path.basename(xlsx_path))[0]
        csv_path = os.path.join(output_dir, f"{stem}.csv")
        png_path = os.path.join(
            output_dir, f"Heatmap_{safe_team}_{safe_date}.png"
        )

        # Excel 2003: родная кодировка русского Windows (cp1251).
        df_out.to_csv(
            csv_path,
            index=False,
            sep=";",
            encoding="cp1251",
            errors="replace",
        )
        if self.pair_lookup:
            first_pair = next(iter(self.pair_lookup.values()))
            self._draw_match_overlay(*first_pair)
            self.fig.savefig(png_path, dpi=160)

        messagebox.showinfo(
            "Сохранено",
            "Сохранены файлы:\n"
            f"{xlsx_path}\n"
            f"{csv_path}\n"
            f"{png_path}",
        )

    def reset_all(self):
        self.main_block.clear_all()
        for block in self.cand_blocks:
            block.clear_all()
        for item in self.res_tree.get_children():
            self.res_tree.delete(item)
        self.export_rows = []
        self.pair_lookup = {}
        self.btn_export.config(state=tk.DISABLED)
        self._draw_empty_pitch(
            "Выберите подстроку для просмотра тепловой карты"
        )
        self.status_var.set(
            "Все карточки, результаты и график очищены."
        )


if __name__ == "__main__":
    root = tk.Tk()
    app = FootballTacticsApp(root)
    root.mainloop()