from collections import Counter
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
    compute_similarity_details,
    parse_flashscore_url,
)
import pandas as pd

# Минимальный порог схожести, при котором совпадение выводится в таблицу.
SIMILARITY_THRESHOLD = 70.0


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
        self.tree.heading("date", text="Дата матча (двойной клик — правка)")
        self.tree.heading("data", text="Данные")
        self.tree.column("team", width=170, anchor="w")
        self.tree.column("date", width=170, anchor="center")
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
            if not new_date:
                return
            try:
                if new_date != current_date:
                    vals = list(self.tree.item(item, "values"))
                    vals[1] = new_date
                    self.tree.item(item, values=vals)
                idx = self.tree.index(item)
                if 0 <= idx < len(self.matches_data):
                    self.matches_data[idx]["date"] = new_date
                    self.matches_data[idx]["manual_date"] = True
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
                    "manual_date": False,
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

        # ------------------------------------------------------------------
        # Вкладка 2: прокручиваемый контейнер для 5 карточек кандидатов.
        # ------------------------------------------------------------------
        tab2 = tk.Frame(self.notebook, bg="#1e2124", padx=10, pady=10)
        self.notebook.add(tab2, text=" 2. Пять кандидатов ")

        candidates_container = tk.Frame(tab2, bg="#1e2124")
        candidates_container.pack(fill=tk.BOTH, expand=True)

        self.candidates_canvas = tk.Canvas(
            candidates_container, bg="#1e2124", highlightthickness=0
        )
        self._candidates_vscroll = ttk.Scrollbar(
            candidates_container,
            orient="vertical",
            command=self.candidates_canvas.yview,
        )
        self.candidates_canvas.configure(
            yscrollcommand=self._candidates_vscroll.set
        )

        self._candidates_vscroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.candidates_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        grid_frame = tk.Frame(self.candidates_canvas, bg="#1e2124")
        self._candidates_window_id = self.candidates_canvas.create_window(
            (0, 0), window=grid_frame, anchor="nw"
        )

        grid_frame.bind(
            "<Configure>", self._on_candidates_frame_configure
        )
        self.candidates_canvas.bind(
            "<Configure>", self._on_candidates_canvas_configure
        )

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

        # Колесо мыши прокручивает кандидатов, только когда активна 2-я вкладка.
        self.root.bind_all("<MouseWheel>", self._on_candidates_mousewheel)

        tab3 = tk.Frame(self.notebook, bg="#1e2124", padx=10, pady=10)
        self.notebook.add(tab3, text=" 3. Совпадения и отчёт ")
        ctrl_bar = tk.Frame(tab3, bg="#1e2124")
        ctrl_bar.pack(fill=tk.X, pady=(0, 8))
        tk.Button(
            ctrl_bar,
            text="▶ ЗАПУСТИТЬ СРАВНЕНИЕ (каждый с каждым)",
            bg="#5865f2",
            fg="white",
            font=("Arial", 10, "bold"),
            padx=14,
            pady=6,
            command=self.run_comparison,
        ).pack(side=tk.LEFT)
        self.btn_export = tk.Button(
            ctrl_bar,
            text="💾 Экспортировать Excel и CSV",
            bg="#3ba55c",
            fg="white",
            font=("Arial", 9, "bold"),
            padx=12,
            pady=6,
            state=tk.DISABLED,
            command=self.export_results,
        )
        self.btn_export.pack(side=tk.LEFT, padx=10)
        # Новая кнопка: сравнение двух сохранённых отчётов.
        self.btn_compare = tk.Button(
            ctrl_bar,
            text="⚖ Сравнить 2 отчёта (Команда А vs Команда Б)",
            bg="#faa61a",
            fg="black",
            font=("Arial", 9, "bold"),
            padx=12,
            pady=6,
            command=self.compare_two_reports,
        )
        self.btn_compare.pack(side=tk.LEFT, padx=6)

        # Итоговая таблица растянута на 100% ширины окна.
        results_frame = tk.Frame(tab3, bg="#282b30")
        results_frame.pack(fill=tk.BOTH, expand=True)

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
            results_frame, columns=columns, show="headings", height=20
        )
        self.res_tree.heading(
            "main_team", text="Основная команда / Матч кандидата"
        )
        self.res_tree.heading("main_date", text="Дата матча (Основная)")
        self.res_tree.heading(
            "comp_team", text="Команда сравнения / Совпадения"
        )
        self.res_tree.heading("comp_date", text="Дата / Статистика (Сравнение)")
        self.res_tree.heading("hm_pct", text="Карты (%)")
        self.res_tree.heading("stat_pct", text="Статистика (%)")
        self.res_tree.heading("stability", text="Стабильность матча")
        self.res_tree.column("main_team", width=300, anchor="w", stretch=True)
        self.res_tree.column("main_date", width=120, anchor="center", stretch=True)
        self.res_tree.column("comp_team", width=300, anchor="w", stretch=True)
        self.res_tree.column("comp_date", width=180, anchor="w", stretch=True)
        self.res_tree.column("hm_pct", width=85, anchor="center", stretch=True)
        self.res_tree.column("stat_pct", width=95, anchor="center", stretch=True)
        self.res_tree.column("stability", width=130, anchor="center", stretch=True)
        self.res_tree.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)

        memo_text = (
            f"СПРАВКА: В таблицу выводятся только совпадения выше порога {SIMILARITY_THRESHOLD:.0f}%.\n"
            "СПРАВКА: М1, М2, М3 — три последних матча основной команды (от самого свежего М1 к более раннему М3); "
            "«Совпадений: X/3» — сколько из 3 игр совпало выше порога.\n"
            "СПРАВКА: Карты (%) — схожесть расстановки и зон активности игроков на поле.\n"
            "СПРАВКА: Статистика (%) — схожесть владения мячом, количества ударов и темпа игры.\n"
            "СПРАВКА: Стабильность (%) — соответствие рисунка игры базовому стилю команды; "
            "Тренд (+/- %) — сдвиг интенсивности относительно прошлой игры.\n"
            "СПРАВКА: Линия (м) — средняя высота расположения команды на поле "
            "(< 48 м — низкий блок и контратаки; 48–54 м — сбалансированная игра; "
            "> 55 м — высокий прессинг)."
        )
        self.memo_text = tk.Text(
            results_frame,
            height=8,
            wrap=tk.WORD,
            bg="#282b30",
            fg="#b9bbbe",
            font=("Arial", 8),
            relief=tk.FLAT,
            bd=0,
            padx=6,
            pady=4,
        )
        self.memo_text.insert("1.0", memo_text)
        self.memo_text.config(state=tk.DISABLED)
        self.memo_text.pack(side=tk.BOTTOM, fill=tk.X, padx=6, pady=(0, 4))

    # ------------------------------------------------------------------
    # Прокрутка вкладки кандидатов.
    # ------------------------------------------------------------------
    def _on_candidates_frame_configure(self, _event=None):
        try:
            self.candidates_canvas.configure(
                scrollregion=self.candidates_canvas.bbox("all")
            )
        except tk.TclError:
            pass

    def _on_candidates_canvas_configure(self, event):
        try:
            self.candidates_canvas.itemconfigure(
                self._candidates_window_id, width=event.width
            )
        except tk.TclError:
            pass

    def _on_candidates_mousewheel(self, event):
        # Прокручиваем кандидатов только когда активна 2-я вкладка.
        try:
            current_tab = self.notebook.select()
            if not current_tab:
                return
            if self.notebook.index(current_tab) != 1:
                return
        except Exception:
            return
        try:
            delta = event.delta
            if delta == 0:
                return
            self.candidates_canvas.yview_scroll(
                int(-1 * (delta / 120)), "units"
            )
        except tk.TclError:
            pass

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
                # Берём именно те даты и названия, которые сейчас отображаются
                # в таблицах (с учётом ручной правки).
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

                # КРИТИЧНО: если пользователь редактировал дату вручную
                # (manual_date=True), НЕ перезаписываем её из ZIP/манифеста.
                if existing.get("manual_date"):
                    final_date = existing.get("date", csv_date)
                    manual_flag = True
                else:
                    final_date = metadata.get(
                        "date", existing.get("date", csv_date)
                    )
                    manual_flag = bool(metadata.get("manual_date", False))

                match_data = {
                    "team": team_name,
                    "opponent": opponent_name,
                    "date": final_date,
                    "url": metadata.get("url", existing.get("url", "")),
                    "df": df,
                    "sig": build_match_signature(df),
                    "manual_date": manual_flag,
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

    def _format_stats(self, raw_info):
        poss = raw_info.get("poss") or 0
        shots = raw_info.get("shots") or 0
        line = raw_info.get("avg_x") or 0
        return (
            f"Владение:{poss:.0f}% | "
            f"Удары:{shots} | "
            f"Линия:{line}м"
        )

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

        threshold = SIMILARITY_THRESHOLD

        # Сводный рейтинг собирается по конкретным матчам кандидатов,
        # которые совпали хотя бы с одним матчем основной команды выше порога.
        # Ключ — id() объекта матча кандидата (уникален в рамках списка).
        summary_entries = {}

        for match_index, main_match in enumerate(
            self.main_block.matches_data[:3], 1
        ):
            raw_info = (main_match.get("sig") or {}).get(
                "raw_info", {}
            ) or {}
            team_summary = self._format_stats(raw_info)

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
                "Ранг совпадения": "—",
                "Соответствие (%)": "",
                "Карты (%)": "",
                "Статистика (%)": "",
            })

            # Сравнение текущего матча основной команды со ВСЕМИ матчами кандидатов.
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

            matches_above = [
                entry for entry in scored if entry[0] >= threshold
            ]

            if matches_above:
                for rank, (
                    total_pct,
                    hm_pct,
                    stat_pct,
                    candidate,
                ) in enumerate(matches_above, 1):
                    cand_stability_display = (
                        f"{candidate.get('match_stability', 100.0)}% "
                        f"({candidate.get('trend_delta', 0.0):+.1f}%)"
                    )
                    self.res_tree.insert(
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
                        "Ранг совпадения": rank,
                        "Соответствие (%)": total_pct,
                        "Карты (%)": hm_pct,
                        "Статистика (%)": stat_pct,
                    })

                    cid = id(candidate)
                    if cid not in summary_entries:
                        summary_entries[cid] = {
                            "candidate": candidate,
                            "matches": [],
                        }
                    summary_entries[cid]["matches"].append(
                        (match_index, total_pct, hm_pct, stat_pct)
                    )
            else:
                self.res_tree.insert(
                    parent_id,
                    tk.END,
                    values=(
                        f"Нет совпадений выше порога {threshold:.0f}%",
                        main_match["date"],
                        "—",
                        "—",
                        "—",
                        "—",
                        "—",
                    ),
                )

        # ------------------------------------------------------------------
        # Итоговый сводный рейтинг: конкретные матчи кандидатов,
        # совпавшие хотя бы с одним матчем основной команды выше порога.
        # ------------------------------------------------------------------
        main_stats_raws = [
            (match.get("sig") or {}).get("raw_info", {}) or {}
            for match in self.main_block.matches_data[:3]
            if match.get("sig") is not None
        ]
        if main_stats_raws:
            m_poss = (
                sum(r.get("poss") or 0 for r in main_stats_raws)
                / len(main_stats_raws)
            )
            m_shots = (
                sum(r.get("shots") or 0 for r in main_stats_raws)
                / len(main_stats_raws)
            )
            m_line = (
                sum(r.get("avg_x") or 0 for r in main_stats_raws)
                / len(main_stats_raws)
            )
        else:
            m_poss = 0.0
            m_shots = 0.0
            m_line = 0.0
        main_summary_text = (
            f"Осн: Владение:{m_poss:.0f}%|"
            f"Удары:{m_shots:.0f}|"
            f"Линия:{m_line:.1f}м"
        )

        parent_sum = self.res_tree.insert(
            "",
            tk.END,
            open=True,
            values=(
                "🏆 ИТОГОВЫЙ СВОДНЫЙ РЕЙТИНГ (матчи выше порога)",
                "Все 3 матча",
                "— Совпадения выше порога —",
                main_summary_text,
                "",
                "",
                f"{self.main_block.stability_score}%",
            ),
        )
        self.export_rows.append({
            "Основная команда": (
                "🏆 ИТОГОВЫЙ СВОДНЫЙ РЕЙТИНГ (матчи выше порога)"
            ),
            "Дата матча (Основная)": "Все 3 матча",
            "Стабильность матча (Основная)": (
                f"{self.main_block.stability_score}%"
            ),
            "Тренд (Основная)": "",
            "Команда сравнения": "— Совпадения выше порога —",
            "Дата матча (Сравнение)": main_summary_text,
            "Стабильность матча (Сравнение)": "",
            "Тренд (Сравнение)": "",
            "Ранг совпадения": "—",
            "Соответствие (%)": "",
            "Карты (%)": "",
            "Статистика (%)": "",
        })

        sorted_summary = sorted(
            summary_entries.values(),
            key=lambda entry: max(m[1] for m in entry["matches"]),
            reverse=True,
        )

        if sorted_summary:
            for entry in sorted_summary:
                candidate = entry["candidate"]
                cand_matches_info = " | ".join(
                    f"М{m[0]}: {m[1]:.1f}%"
                    for m in sorted(entry["matches"], key=lambda x: x[0])
                )
                best_match = max(entry["matches"], key=lambda x: x[1])
                cand_raw = (candidate.get("sig") or {}).get(
                    "raw_info", {}
                ) or {}
                cand_stats_text = self._format_stats(cand_raw)
                cand_stability = candidate.get("match_stability", 100.0)

                self.res_tree.insert(
                    parent_sum,
                    tk.END,
                    values=(
                        f"   ↳ {candidate['team']}",
                        candidate["date"],
                        f"Совпадения: {cand_matches_info}",
                        cand_stats_text,
                        f"{best_match[2]}%",
                        f"{best_match[3]}%",
                        f"{cand_stability:.1f}%",
                    ),
                )
                self.export_rows.append({
                    "Основная команда": "🏆 ИТОГОВЫЙ СВОДНЫЙ РЕЙТИНГ",
                    "Дата матча (Основная)": candidate["date"],
                    "Стабильность матча (Основная)": (
                        f"{self.main_block.stability_score}%"
                    ),
                    "Тренд (Основная)": "",
                    "Команда сравнения": candidate["team"],
                    "Дата матча (Сравнение)": cand_matches_info,
                    "Стабильность матча (Сравнение)": (
                        f"{cand_stability:.1f}%"
                    ),
                    "Тренд (Сравнение)": "",
                    "Ранг совпадения": (
                        f"Совпадений: {len(entry['matches'])}/3"
                    ),
                    "Соответствие (%)": round(best_match[1], 1),
                    "Карты (%)": round(best_match[2], 1),
                    "Статистика (%)": round(best_match[3], 1),
                    "Аналог Владение (%)": round(
                        cand_raw.get("poss") or 0, 1
                    ),
                    "Аналог Удары": cand_raw.get("shots") or 0,
                    "Аналог Линия (м)": round(
                        cand_raw.get("avg_x") or 0, 1
                    ),
                })
        else:
            self.res_tree.insert(
                parent_sum,
                tk.END,
                values=(
                    f"   Нет матчей кандидатов выше порога {threshold:.0f}%",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                    "—",
                ),
            )

        # Справочные строки с расшифровкой всех обозначений.
        for memo_text in (
            f"СПРАВКА: В таблицу выводятся только совпадения выше порога {SIMILARITY_THRESHOLD:.0f}%.",
            "СПРАВКА: М1, М2, М3 — три последних матча основной команды (от самого свежего М1 к более раннему М3); «Совпадений: X/3» — сколько из 3 игр совпало выше порога.",
            "СПРАВКА: Карты (%) — схожесть расстановки и зон активности игроков на поле.",
            "СПРАВКА: Статистика (%) — схожесть владения мячом, количества ударов и темпа игры.",
            "СПРАВКА: Стабильность (%) — соответствие рисунка игры базовому стилю команды; Тренд (+/- %) — сдвиг интенсивности относительно прошлой игры.",
            "СПРАВКА: Линия < 48 м — игра от обороны (низкий блок, контратаки, «автобус»).",
            "СПРАВКА: Линия 48–54 м — сбалансированная, позиционная игра в середине поля.",
            "СПРАВКА: Линия > 55 м — высокая линия обороны и активный прессинг на чужой половине.",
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
                "Ранг совпадения": "",
                "Соответствие (%)": "",
                "Карты (%)": "",
                "Статистика (%)": "",
            })

        self.btn_export.config(state=tk.NORMAL)
        self.status_var.set(
            f"Сравнение завершено. Показаны совпадения выше порога "
            f"{threshold:.0f}% по каждому матчу и в сводном рейтинге."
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

        columns_order = [
            "Основная команда",
            "Дата матча (Основная)",
            "Стабильность матча (Основная)",
            "Тренд (Основная)",
            "Команда сравнения",
            "Дата матча (Сравнение)",
            "Стабильность матча (Сравнение)",
            "Тренд (Сравнение)",
            "Ранг совпадения",
            "Соответствие (%)",
            "Карты (%)",
            "Статистика (%)",
            "Аналог Владение (%)",
            "Аналог Удары",
            "Аналог Линия (м)",
        ]
        df_out = pd.DataFrame(self.export_rows, columns=columns_order)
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

        # Excel 2003: родная кодировка русского Windows (cp1251).
        df_out.to_csv(
            csv_path,
            index=False,
            sep=";",
            encoding="cp1251",
            errors="replace",
        )

        messagebox.showinfo(
            "Сохранено",
            "Сохранены файлы:\n"
            f"{xlsx_path}\n"
            f"{csv_path}",
        )

    # ------------------------------------------------------------------
    # Сравнение двух сохранённых отчётов CSV (Команда А vs Команда Б).
    # ------------------------------------------------------------------
    @staticmethod
    def _detect_csv_encoding(path):
        with open(path, "rb") as raw_file:
            raw = raw_file.read()
        if raw.startswith(b"\xef\xbb\xbf"):
            return "utf-8-sig"
        try:
            raw.decode("utf-8")
            return "utf-8"
        except UnicodeDecodeError:
            return "cp1251"

    @staticmethod
    def _line_style(line_m):
        try:
            line_val = float(line_m)
        except (TypeError, ValueError):
            return "—"
        if line_val <= 0:
            return "—"
        if line_val < 48:
            return "Низкий блок, контратаки"
        if line_val <= 54:
            return "Сбалансированная игра"
        return "Высокий прессинг"

    @staticmethod
    def _style_narrative(line_m):
        """Короткая нарративная характеристика стиля по линии обороны."""
        try:
            val = float(line_m)
        except (TypeError, ValueError):
            return "неизвестно"
        if val <= 0:
            return "неизвестно"
        if val < 48:
            return "низкий блок и контратаки"
        if val <= 54:
            return "сбалансированная игра"
        return "высокий прессинг и активная игра на чужой половине"

    # ------------------------------------------------------------------
    # Парсер CSV-отчёта TOP3_*.csv.
    #
    # Извлекает:
    #   - точные данные по каждому из 3 матчей основной команды (М1..М3):
    #     дату, владение, удары, линию, стабильность, тренд,
    #     список всех совпавших матчей кандидатов;
    #   - полный расклад по итоговым командам-аналогам из блока
    #     «ИТОГОВЫЙ СВОДНЫЙ РЕЙТИНГ»: команда, дата, привязка к М1..М3,
    #     кратность, статистика, проценты, стабильность;
    #   - общие средние показатели команды за 3 матча.
    # ------------------------------------------------------------------
    def _parse_report_csv(self, path):
        encoding = self._detect_csv_encoding(path)
        try:
            df = pd.read_csv(
                path,
                sep=";",
                encoding=encoding,
                dtype=str,
                keep_default_na=False,
            )
        except Exception:
            # Повторная попытка с альтернативной кодировкой.
            for alt_enc in ("cp1251", "utf-8-sig", "utf-8"):
                if alt_enc == encoding:
                    continue
                try:
                    df = pd.read_csv(
                        path,
                        sep=";",
                        encoding=alt_enc,
                        dtype=str,
                        keep_default_na=False,
                    )
                    break
                except Exception:
                    continue
            else:
                raise

        required = [
            "Основная команда",
            "Дата матча (Основная)",
            "Команда сравнения",
            "Дата матча (Сравнение)",
        ]
        missing = [c for c in required if c not in df.columns]
        if missing:
            raise ValueError(
                f"CSV «{os.path.basename(path)}»: отсутствуют колонки "
                f"{', '.join(missing)}."
            )

        report = {
            "team": "",
            "file": os.path.basename(path),
            "matches": {},   # {1: {...}, 2: {...}, 3: {...}}
            "analogs": [],   # список аналогов из итогового рейтинга
            "avg_poss": 0.0,
            "avg_shots": 0.0,
            "avg_line": 0.0,
            "overall_stability": "",
            "total_matches_above": 0,
        }

        current_match_num = None
        in_summary = False

        for _, row in df.iterrows():
            main_col = str(row.get("Основная команда", "")).strip()
            comp_col = str(row.get("Команда сравнения", "")).strip()
            date_main = str(row.get("Дата матча (Основная)", "")).strip()
            date_comp = str(row.get("Дата матча (Сравнение)", "")).strip()

            if not main_col and not comp_col:
                continue
            if main_col.startswith("СПРАВКА"):
                continue

            # ----------------------------------------------------------
            # Итоговый рейтинг (родительская строка блока).
            # ----------------------------------------------------------
            if main_col.startswith("🏆") and date_main == "Все 3 матча":
                in_summary = True
                report["overall_stability"] = str(
                    row.get("Стабильность матча (Основная)", "")
                ).strip()

                # Средние показатели основной команды лежат в date_comp:
                # формат «Осн: Владение:55%|Удары:12|Линия:52.3м»
                m = re.search(r"Владение:\s*([\d.,]+)\s*%", date_comp)
                if m:
                    try:
                        report["avg_poss"] = float(
                            m.group(1).replace(",", ".")
                        )
                    except ValueError:
                        pass
                m = re.search(r"Удары:\s*([\d.,]+)", date_comp)
                if m:
                    try:
                        report["avg_shots"] = float(
                            m.group(1).replace(",", ".")
                        )
                    except ValueError:
                        pass
                m = re.search(r"Линия:\s*([\d.,]+)", date_comp)
                if m:
                    try:
                        report["avg_line"] = float(
                            m.group(1).replace(",", ".")
                        )
                    except ValueError:
                        pass
                continue

            # ----------------------------------------------------------
            # Итоговый рейтинг (дочерние строки — команды-аналоги).
            # ----------------------------------------------------------
            if main_col.startswith("🏆") and in_summary:
                analog_team = comp_col
                if not analog_team or analog_team == "—":
                    continue
                if "Совпадения выше порога" in analog_team:
                    continue

                matches_map = {}
                for mm in re.finditer(
                    r"М(\d+):\s*([\d.,]+)\s*%", date_comp
                ):
                    try:
                        matches_map[int(mm.group(1))] = float(
                            mm.group(2).replace(",", ".")
                        )
                    except ValueError:
                        pass

                match_count = 0
                rank_col = str(row.get("Ранг совпадения", ""))
                mm = re.search(r"Совпадений:\s*(\d+)/", rank_col)
                if mm:
                    match_count = int(mm.group(1))

                try:
                    total_pct = float(
                        str(
                            row.get("Соответствие (%)", "0")
                        ).replace(",", ".")
                    )
                except ValueError:
                    total_pct = 0.0
                try:
                    hm_pct = float(
                        str(row.get("Карты (%)", "0")).replace(",", ".")
                    )
                except ValueError:
                    hm_pct = 0.0
                try:
                    stat_pct = float(
                        str(
                            row.get("Статистика (%)", "0")
                        ).replace(",", ".")
                    )
                except ValueError:
                    stat_pct = 0.0

                stability_str = str(
                    row.get("Стабильность матча (Сравнение)", "")
                ).strip()

                # Статистика аналога (требует обновлённого CSV).
                try:
                    a_poss = float(
                        str(
                            row.get("Аналог Владение (%)", "")
                        ).replace(",", ".")
                        or 0
                    )
                except ValueError:
                    a_poss = 0.0
                try:
                    a_shots = float(
                        str(row.get("Аналог Удары", "")).replace(",", ".")
                        or 0
                    )
                except ValueError:
                    a_shots = 0.0
                try:
                    a_line = float(
                        str(
                            row.get("Аналог Линия (м)", "")
                        ).replace(",", ".")
                        or 0
                    )
                except ValueError:
                    a_line = 0.0

                report["analogs"].append({
                    "team": analog_team,
                    "date": date_main,
                    "matches_map": matches_map,
                    "match_count": match_count,
                    "total_pct": total_pct,
                    "hm_pct": hm_pct,
                    "stat_pct": stat_pct,
                    "stability": stability_str,
                    "poss": a_poss,
                    "shots": a_shots,
                    "line": a_line,
                })
                report["total_matches_above"] += match_count
                continue

            # ----------------------------------------------------------
            # Родительская строка матча основной команды (М1 / М2 / М3).
            # Формат main_col: «Название (Матч N)».
            # Формат comp_col: «Владение:X% | Удары:Y | Линия:Zм».
            # ----------------------------------------------------------
            m = re.match(r"^(.*?)\s*\(Матч\s*(\d+)\)\s*$", main_col)
            if m and "Владение:" in comp_col:
                current_match_num = int(m.group(2))
                if not report["team"]:
                    report["team"] = m.group(1).strip()

                poss = 0.0
                shots = 0.0
                line = 0.0
                mm = re.search(r"Владение:\s*([\d.,]+)\s*%", comp_col)
                if mm:
                    try:
                        poss = float(mm.group(1).replace(",", "."))
                    except ValueError:
                        pass
                mm = re.search(r"Удары:\s*([\d.,]+)", comp_col)
                if mm:
                    try:
                        shots = float(mm.group(1).replace(",", "."))
                    except ValueError:
                        pass
                mm = re.search(r"Линия:\s*([\d.,]+)", comp_col)
                if mm:
                    try:
                        line = float(mm.group(1).replace(",", "."))
                    except ValueError:
                        pass

                stability_str = str(
                    row.get("Стабильность матча (Основная)", "")
                ).strip()
                trend_str = str(
                    row.get("Тренд (Основная)", "")
                ).strip()

                report["matches"][current_match_num] = {
                    "date": date_main,
                    "poss": poss,
                    "shots": shots,
                    "line": line,
                    "stability": stability_str,
                    "trend": trend_str,
                    "candidates": [],
                }
                continue

            # ----------------------------------------------------------
            # Дочерняя строка — кандидат, совпавший с текущим матчем.
            # Формат main_col: «↳ #N: XX.X%».
            # ----------------------------------------------------------
            if main_col.startswith("↳") and current_match_num is not None:
                rank = 0
                total_pct = 0.0
                mm = re.match(
                    r"↳\s*#(\d+):\s*([\d.,]+)\s*%", main_col
                )
                if mm:
                    rank = int(mm.group(1))
                    try:
                        total_pct = float(
                            mm.group(2).replace(",", ".")
                        )
                    except ValueError:
                        total_pct = 0.0

                try:
                    hm_pct = float(
                        str(row.get("Карты (%)", "0")).replace(",", ".")
                    )
                except ValueError:
                    hm_pct = 0.0
                try:
                    stat_pct = float(
                        str(
                            row.get("Статистика (%)", "0")
                        ).replace(",", ".")
                    )
                except ValueError:
                    stat_pct = 0.0

                cand_team = comp_col
                cand_date = date_comp
                cand_stability = str(
                    row.get("Стабильность матча (Сравнение)", "")
                ).strip()
                cand_trend = str(
                    row.get("Тренд (Сравнение)", "")
                ).strip()

                if current_match_num in report["matches"]:
                    report["matches"][current_match_num][
                        "candidates"
                    ].append({
                        "rank": rank,
                        "total_pct": total_pct,
                        "hm_pct": hm_pct,
                        "stat_pct": stat_pct,
                        "team": cand_team,
                        "date": cand_date,
                        "stability": cand_stability,
                        "trend": cand_trend,
                    })
                continue

        # Если по каким-то причинам средние не заполнены — считаем сами.
        if report["matches"]:
            matches_list = list(report["matches"].values())
            if report["avg_poss"] == 0:
                report["avg_poss"] = sum(
                    m["poss"] for m in matches_list
                ) / len(matches_list)
            if report["avg_shots"] == 0:
                report["avg_shots"] = sum(
                    m["shots"] for m in matches_list
                ) / len(matches_list)
            if report["avg_line"] == 0:
                report["avg_line"] = sum(
                    m["line"] for m in matches_list
                ) / len(matches_list)

        return report

    def compare_two_reports(self):
        file_a = filedialog.askopenfilename(
            title="Выберите CSV-отчёт Команды А (TOP3_*.csv)",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not file_a:
            return
        file_b = filedialog.askopenfilename(
            title="Выберите CSV-отчёт Команды Б (TOP3_*.csv)",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not file_b:
            return
        try:
            data_a = self._parse_report_csv(file_a)
            data_b = self._parse_report_csv(file_b)
        except Exception as error:
            messagebox.showerror(
                "Ошибка чтения отчётов",
                f"Не удалось прочитать CSV:\n{error}",
            )
            return
        self._show_comparison_window(data_a, data_b)

    # ------------------------------------------------------------------
    # Окно сравнения: 4 блока.
    # ------------------------------------------------------------------
    def _show_comparison_window(self, data_a, data_b):
        win = tk.Toplevel(self.root)
        win.title(f"Сравнение: {data_a['team']} vs {data_b['team']}")
        win.geometry("1300x780")
        win.configure(bg="#18191c")

        header = tk.Frame(win, bg="#202225", pady=8, padx=12)
        header.pack(fill=tk.X)
        tk.Label(
            header,
            text="⚖ СРАВНЕНИЕ ДВУХ ОТЧЁТОВ",
            bg="#202225",
            fg="white",
            font=("Arial", 12, "bold"),
        ).pack(side=tk.LEFT)
        tk.Label(
            header,
            text=(
                f"Команда А: {data_a['team']}   |   "
                f"Команда Б: {data_b['team']}"
            ),
            bg="#202225",
            fg="#faa61a",
            font=("Arial", 10, "bold"),
        ).pack(side=tk.RIGHT)

        toolbar = tk.Frame(win, bg="#202225", padx=12, pady=4)
        toolbar.pack(fill=tk.X)

        table_frame = tk.Frame(win, bg="#282b30")
        table_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        columns = ("metric", "team_a", "team_b")
        tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", height=25
        )
        tree.heading("metric", text="Показатель / Блок")
        tree.heading("team_a", text=f"Команда А: {data_a['team']}")
        tree.heading("team_b", text=f"Команда Б: {data_b['team']}")
        tree.column("metric", width=260, anchor="w")
        tree.column("team_a", width=480, anchor="w")
        tree.column("team_b", width=480, anchor="w")

        vscroll = ttk.Scrollbar(
            table_frame, orient="vertical", command=tree.yview
        )
        tree.configure(yscrollcommand=vscroll.set)
        vscroll.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        rows_for_export = []

        def add_section(title):
            sid = tree.insert("", tk.END, open=True, values=(title, "", ""))
            rows_for_export.append({
                "metric": title,
                "team_a": "",
                "team_b": "",
            })
            return sid

        def add_row(parent, metric, a_val, b_val):
            tree.insert(parent, tk.END, values=(metric, a_val, b_val))
            rows_for_export.append({
                "metric": metric,
                "team_a": a_val,
                "team_b": b_val,
            })

        # ==================================================================
        # БЛОК 1. ПОМАТЧЕВЫЙ ПРОФИЛЬ (М1, М2, М3) — парное сравнение.
        # ==================================================================
        block1 = add_section(
            "БЛОК 1. ПОМАТЧЕВЫЙ ПРОФИЛЬ (М1 vs М1, М2 vs М2, М3 vs М3)"
        )

        def fmt_match(m):
            if not m:
                return "—"
            return (
                f"Дата: {m['date'] or '—'} | "
                f"Владение: {m['poss']:.1f}% | "
                f"Удары: {m['shots']:.0f} | "
                f"Линия: {m['line']:.1f}м | "
                f"Стабильность: {m['stability'] or '—'} | "
                f"Тренд: {m['trend'] or '—'}"
            )

        def fmt_delta(ma, mb):
            if not ma or not mb:
                return "—"
            return (
                f"Δ Владение: {ma['poss'] - mb['poss']:+.1f}% | "
                f"Δ Удары: {ma['shots'] - mb['shots']:+.0f} | "
                f"Δ Линия: {ma['line'] - mb['line']:+.1f}м"
            )

        for i in range(1, 4):
            ma = data_a["matches"].get(i)
            mb = data_b["matches"].get(i)
            add_row(block1, f"М{i}", fmt_match(ma), fmt_match(mb))
            add_row(block1, f"Δ М{i}", fmt_delta(ma, mb), "")

        # ==================================================================
        # БЛОК 2. ПОМАТЧЕВЫЙ РАСКЛАД ПО АНАЛОГАМ.
        # ==================================================================
        block2 = add_section(
            "БЛОК 2. ПОМАТЧЕВЫЙ РАСКЛАД ПО ИТОГОВЫМ КОМАНДАМ-АНАЛОГАМ"
        )

        def fmt_analog_binding(an):
            if not an["matches_map"]:
                return "—"
            parts = [
                f"М{k}: {v:.1f}%"
                for k, v in sorted(an["matches_map"].items())
            ]
            return (
                f"{an['date'] or '—'} | "
                f"{' | '.join(parts)} | "
                f"Совп: {an['match_count']}/3"
            )

        def fmt_analog_stats(an):
            return (
                f"Владение: {an['poss']:.1f}% | "
                f"Удары: {an['shots']:.0f} | "
                f"Линия: {an['line']:.1f}м | "
                f"Карты: {an['hm_pct']:.1f}% | "
                f"Стат: {an['stat_pct']:.1f}% | "
                f"Стаб: {an['stability'] or '—'}"
            )

        a_section = tree.insert(
            block2,
            tk.END,
            open=True,
            values=(f"▸ Команда А: {data_a['team']}", "", ""),
        )
        rows_for_export.append({
            "metric": f"▸ Команда А: {data_a['team']}",
            "team_a": "",
            "team_b": "",
        })
        if data_a["analogs"]:
            for i, an in enumerate(data_a["analogs"], 1):
                add_row(
                    a_section,
                    f"Аналог {i}: {an['team']}",
                    fmt_analog_binding(an),
                    "",
                )
                add_row(
                    a_section,
                    f"   Статистика аналога {i}",
                    fmt_analog_stats(an),
                    "",
                )
        else:
            add_row(a_section, "Аналоги не найдены", "", "")

        b_section = tree.insert(
            block2,
            tk.END,
            open=True,
            values=(f"▸ Команда Б: {data_b['team']}", "", ""),
        )
        rows_for_export.append({
            "metric": f"▸ Команда Б: {data_b['team']}",
            "team_a": "",
            "team_b": "",
        })
        if data_b["analogs"]:
            for i, an in enumerate(data_b["analogs"], 1):
                add_row(
                    b_section,
                    f"Аналог {i}: {an['team']}",
                    "",
                    fmt_analog_binding(an),
                )
                add_row(
                    b_section,
                    f"   Статистика аналога {i}",
                    "",
                    fmt_analog_stats(an),
                )
        else:
            add_row(b_section, "Аналоги не найдены", "", "")

        # ==================================================================
        # БЛОК 3. ПЕРЕКРЁСТНЫЙ АНАЛИЗ СЦЕНАРИЕВ И ОБЩИХ АНАЛОГОВ.
        # ==================================================================
        block3 = add_section(
            "БЛОК 3. ПЕРЕКРЁСТНЫЙ АНАЛИЗ СЦЕНАРИЕВ И ОБЩИХ АНАЛОГОВ"
        )

        def range_str(values):
            if not values:
                return "—"
            return f"{min(values):.1f} – {max(values):.1f}"

        a_poss_vals = [m["poss"] for m in data_a["matches"].values()]
        b_poss_vals = [m["poss"] for m in data_b["matches"].values()]
        a_shots_vals = [m["shots"] for m in data_a["matches"].values()]
        b_shots_vals = [m["shots"] for m in data_b["matches"].values()]
        a_line_vals = [m["line"] for m in data_a["matches"].values()]
        b_line_vals = [m["line"] for m in data_b["matches"].values()]

        add_row(
            block3,
            "Владение (мин–макс, %)",
            range_str(a_poss_vals),
            range_str(b_poss_vals),
        )
        add_row(
            block3,
            "Удары (мин–макс)",
            range_str(a_shots_vals),
            range_str(b_shots_vals),
        )
        add_row(
            block3,
            "Линия обороны (мин–макс, м)",
            range_str(a_line_vals),
            range_str(b_line_vals),
        )

        a_teams = {an["team"] for an in data_a["analogs"]}
        b_teams = {an["team"] for an in data_b["analogs"]}
        common = sorted(a_teams & b_teams)
        add_row(
            block3,
            "Общие тактические аналоги",
            ", ".join(common) if common else "—",
            "",
        )

        style_a = self._style_narrative(data_a["avg_line"])
        style_b = self._style_narrative(data_b["avg_line"])
        add_row(
            block3,
            "Оценка взаимодействия стилей",
            f"Команда А — {style_a}; Команда Б — {style_b}",
            "",
        )

        # ==================================================================
        # БЛОК 4. ИТОГОВЫЕ СВОДНЫЕ СРЕДНИЕ ПОКАЗАТЕЛИ.
        # ==================================================================
        block4 = add_section("БЛОК 4. ИТОГОВЫЕ СВОДНЫЕ СРЕДНИЕ")

        add_row(
            block4,
            "Среднее владение (%)",
            f"{data_a['avg_poss']:.1f}%",
            f"{data_b['avg_poss']:.1f}%",
        )
        add_row(
            block4,
            "Средние удары",
            f"{data_a['avg_shots']:.1f}",
            f"{data_b['avg_shots']:.1f}",
        )
        add_row(
            block4,
            "Средняя линия обороны (м)",
            f"{data_a['avg_line']:.1f} м",
            f"{data_b['avg_line']:.1f} м",
        )
        add_row(
            block4,
            "Общая стабильность (%)",
            data_a["overall_stability"] or "—",
            data_b["overall_stability"] or "—",
        )
        add_row(
            block4,
            "Всего совпавших матчей-аналогов ≥70%",
            str(data_a["total_matches_above"]),
            str(data_b["total_matches_above"]),
        )

        # Кнопка сохранения.
        def save_comparison():
            self._save_comparison_excel(data_a, data_b, rows_for_export, win)

        tk.Button(
            toolbar,
            text="💾 Сохранить сравнение в Excel и CSV",
            bg="#3ba55c",
            fg="white",
            font=("Arial", 9, "bold"),
            padx=12,
            pady=6,
            command=save_comparison,
        ).pack(side=tk.LEFT)

        memo = tk.Label(
            win,
            text=(
                "Блок 1 — парное сравнение М1, М2, М3 (точные показатели + дельты). "
                "Блок 2 — все аналоги из итогового рейтинга с привязкой к М1/М2/М3. "
                "Блок 3 — разброс показателей, общие аналоги и оценка стилей. "
                "Блок 4 — средние за 3 матча. "
                "Примечание: статистика аналогов (Владение/Удары/Линия) доступна "
                "только в CSV обновлённого формата."
            ),
            justify=tk.LEFT,
            bg="#18191c",
            fg="#b9bbbe",
            font=("Arial", 8),
            wraplength=1240,
        )
        memo.pack(fill=tk.X, padx=10, pady=(0, 4))

        tk.Button(
            win,
            text="Закрыть",
            bg="#4f545c",
            fg="white",
            command=win.destroy,
        ).pack(pady=6)

    def _save_comparison_excel(self, data_a, data_b, rows, parent):
        safe_a = re.sub(
            r'[<>:"/\\|?*]+', "_", data_a["team"]
        ).strip(" .") or "TeamA"
        safe_b = re.sub(
            r'[<>:"/\\|?*]+', "_", data_b["team"]
        ).strip(" .") or "TeamB"
        base_name = f"Compare_{safe_a}_vs_{safe_b}"

        xlsx_path = filedialog.asksaveasfilename(
            parent=parent,
            title="Сохранить сравнительный отчёт",
            defaultextension=".xlsx",
            initialfile=f"{base_name}.xlsx",
            filetypes=[("Excel files", "*.xlsx")],
        )
        if not xlsx_path:
            return

        df = pd.DataFrame(
            rows, columns=["metric", "team_a", "team_b"]
        )
        df.columns = [
            "Показатель",
            f"Команда А: {data_a['team']}",
            f"Команда Б: {data_b['team']}",
        ]

        try:
            df.to_excel(xlsx_path, index=False)
        except ImportError as error:
            messagebox.showerror(
                "Не удалось сохранить Excel",
                f"Для экспорта XLSX нужен openpyxl: {error}",
                parent=parent,
            )
            return

        output_dir = os.path.dirname(xlsx_path) or "."
        stem = os.path.splitext(os.path.basename(xlsx_path))[0]
        csv_path = os.path.join(output_dir, f"{stem}.csv")

        df.to_csv(
            csv_path,
            index=False,
            sep=";",
            encoding="cp1251",
            errors="replace",
        )

        messagebox.showinfo(
            "Сохранено",
            "Сохранены файлы:\n"
            f"{xlsx_path}\n"
            f"{csv_path}",
            parent=parent,
        )

    def reset_all(self):
        self.main_block.clear_all()
        for block in self.cand_blocks:
            block.clear_all()
        for item in self.res_tree.get_children():
            self.res_tree.delete(item)
        self.export_rows = []
        self.btn_export.config(state=tk.DISABLED)
        self.status_var.set(
            "Все карточки, результаты и таблица очищены."
        )


if __name__ == "__main__":
    root = tk.Tk()
    app = FootballTacticsApp(root)
    root.mainloop()