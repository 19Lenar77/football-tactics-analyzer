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


def _to_float(value, default=0.0):
    """Безопасное преобразование строки в float (с заменой запятой)."""
    if value is None:
        return default
    s = str(value).replace(",", ".").strip()
    if not s or s == "—":
        return default
    try:
        return float(s)
    except (TypeError, ValueError):
        return default


def _to_float_opt(value):
    """Преобразование в float или None, если значение пустое/нечисловое."""
    if value is None:
        return None
    s = str(value).replace(",", ".").strip()
    if not s or s == "—":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _first_number(value):
    """Извлекает первое число из строки (например, '85.0% (+1.0%)' -> 85.0)."""
    m = re.search(r"[-+]?\d+(?:[.,]\d+)?", str(value))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", "."))
    except ValueError:
        return None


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
    # Парсер CSV-отчёта TOP3_*.csv (чтение строго по индексам столбцов).
    # ------------------------------------------------------------------
    def _parse_report_csv(self, path):
        encodings = ("cp1251", "utf-8-sig", "utf-8")
        df = None
        last_error = None
        for enc in encodings:
            try:
                df = pd.read_csv(
                    path,
                    sep=";",
                    encoding=enc,
                    dtype=str,
                    keep_default_na=False,
                )
                break
            except Exception as err:
                last_error = err
                continue
        if df is None:
            raise ValueError(
                f"Не удалось прочитать CSV «{os.path.basename(path)}»: "
                f"{last_error}"
            )

        report = {
            "team": "",
            "file": os.path.basename(path),
            "matches": [],
            "analogs": [],
            "avg_poss": 0.0,
            "avg_shots": 0.0,
            "avg_line": 0.0,
            "overall_stability": "",
        }

        def cell(vals, idx):
            return vals[idx].strip() if idx < len(vals) else ""

        in_summary = False
        current_match = None

        for _, row in df.iterrows():
            vals = [str(x).strip() for x in row.tolist()]
            if not any(vals):
                continue
            c0 = cell(vals, 0)
            c1 = cell(vals, 1)
            c2 = cell(vals, 2)
            c3 = cell(vals, 3)
            c4 = cell(vals, 4)
            c5 = cell(vals, 5)
            c6 = cell(vals, 6)
            c8 = cell(vals, 8)
            c9 = cell(vals, 9)
            c10 = cell(vals, 10)
            c11 = cell(vals, 11)
            c12 = cell(vals, 12)
            c13 = cell(vals, 13)
            c14 = cell(vals, 14)

            if c0.startswith("СПРАВКА"):
                continue

            if "ИТОГОВЫЙ" in c0 and c1 == "Все 3 матча":
                in_summary = True
                report["overall_stability"] = c2
                m = re.search(r"Владение:\s*([\d.,]+)\s*%", c5)
                if m:
                    report["avg_poss"] = _to_float(m.group(1), 0.0)
                m = re.search(r"Удары:\s*([\d.,]+)", c5)
                if m:
                    report["avg_shots"] = _to_float(m.group(1), 0.0)
                m = re.search(r"Линия:\s*([\d.,]+)", c5)
                if m:
                    report["avg_line"] = _to_float(m.group(1), 0.0)
                continue

            if "ИТОГОВЫЙ" in c0 and in_summary and c1 != "Все 3 матча":
                analog_team = c4
                if not analog_team or analog_team == "—":
                    continue
                match_count = 0
                mm = re.search(r"Совпадений:\s*(\d+)/", c8)
                if mm:
                    match_count = int(mm.group(1))
                report["analogs"].append({
                    "team": analog_team,
                    "date": c1,
                    "matches_str": c5,
                    "match_count": match_count,
                    "total_pct": _to_float(c9, 0.0),
                    "hm_pct": _to_float(c10, 0.0),
                    "stat_pct": _to_float(c11, 0.0),
                    "stability": c6,
                    "poss": _to_float_opt(c12),
                    "shots": _to_float_opt(c13),
                    "line": _to_float_opt(c14),
                })
                continue

            if not in_summary and "Владение:" in c4:
                if not report["team"]:
                    report["team"] = c0
                poss_m = re.search(r"Владение:\s*([\d.,]+)", c4)
                shots_m = re.search(r"Удары:\s*([\d.,]+)", c4)
                line_m = re.search(r"Линия:\s*([\d.,]+)", c4)
                current_match = {
                    "idx": len(report["matches"]) + 1,
                    "date": c1,
                    "stability": c2,
                    "trend": c3,
                    "poss": _to_float(poss_m.group(1), 0.0) if poss_m else 0.0,
                    "shots": _to_float(shots_m.group(1), 0.0) if shots_m else 0.0,
                    "line": _to_float(line_m.group(1), 0.0) if line_m else 0.0,
                    "rest": c5,
                    "matched_analogs": [],
                }
                report["matches"].append(current_match)
                continue

            if not in_summary and current_match is not None and c4 and c4 != "—":
                current_match["matched_analogs"].append(
                    f"{c4} ({c5}: {c9}%)"
                )

        if not report["team"]:
            raise ValueError("В файле не найдена основная команда.")
        return report

    def _describe_match_style(self, m):
        if m["line"] < 48.0:
            zone = "низкий оборонительный блок и ставка на контратаки"
        elif m["line"] <= 54.0:
            zone = "сбалансированная позиционная игра в середине поля"
        else:
            zone = "высокий прессинг и давление на половине соперника"
        if m["poss"] >= 58.0 and m["shots"] >= 16:
            tempo = "активное доминирование с мячом"
        elif m["poss"] <= 43.0:
            tempo = "игра вторым номером без мяча"
        else:
            tempo = "умеренный темп контроля"
        return (
            f"Владение {m['poss']:.0f}%, Удары {m['shots']:.0f}, Линия {m['line']:.1f}м "
            f"(Стаб. {m['stability']}, Тренд {m['trend']}) — {tempo}, {zone}."
        )

    def _describe_analog(self, an):
        diff = an["stat_pct"] - an["hm_pct"]
        if diff > 5.0:
            nature = "совпадение за счёт темпа, владения и ударов"
        elif diff < -5.0:
            nature = "совпадение за счёт расстановки и зон на поле"
        else:
            nature = "равное совпадение и по схемам, и по темпу"
        stab_num = _first_number(an["stability"]) or 0.0
        if stab_num >= 74.0:
            stab_txt = "стабильный эталон"
        elif stab_num >= 70.0:
            stab_txt = "умеренно стабильный"
        else:
            stab_txt = "нестабильный всплеск"
        extra = ""
        if an["poss"] is not None and an["line"] is not None:
            extra = f" [Влад:{an['poss']:.0f}%, Уд:{an['shots']:.0f}, Лин:{an['line']:.1f}м]"
        return (
            f"{an['matches_str']} ({an['match_count']}/3) | "
            f"Карты {an['hm_pct']:.1f}%, Стат {an['stat_pct']:.1f}% ({nature}; "
            f"стаб. аналога {an['stability']} — {stab_txt}){extra}"
        )
    def compare_two_reports(self):
     try:
         from football_excel_2003 import open_football_compare_dialog
         return open_football_compare_dialog(self)
     except Exception:
         import traceback
         messagebox.showerror("Ошибка сравнения", traceback.format_exc())
         return

        from football_excel_2003 import open_football_compare_dialog
        return open_football_compare_dialog(self)

        
        if not path_a:
            return
        path_b = filedialog.askopenfilename(
            title="Выберите CSV-отчёт Команды Б",
            filetypes=[("CSV reports", "*.csv")],
        )
        if not path_b:
            return

        try:
            rep_a = self._parse_report_csv(path_a)
            rep_b = self._parse_report_csv(path_b)
        except Exception as err:
            messagebox.showerror("Ошибка чтения отчётов", str(err))
            return

        win = tk.Toplevel(self.root)
        win.title(f"Тактическое сравнение: {rep_a['team']} vs {rep_b['team']}")
        win.geometry("1260x760")
        win.configure(bg="#18191c")

        top = tk.Frame(win, bg="#202225", padx=12, pady=8)
        top.pack(fill=tk.X)
        tk.Label(
            top,
            text=f"СРАВНЕНИЕ ОТЧЁТОВ: {rep_a['team'].upper()}  vs  {rep_b['team'].upper()}",
            bg="#202225",
            fg="#faa61a",
            font=("Arial", 12, "bold"),
        ).pack(side=tk.LEFT)

        cmp_export_rows = []

        def save_cmp_excel():
            safe_a = re.sub(r'[<>:"/\\|?*]+', "_", rep_a["team"]).strip(" .")
            safe_b = re.sub(r'[<>:"/\\|?*]+', "_", rep_b["team"]).strip(" .")
            xlsx_p = filedialog.asksaveasfilename(
                parent=win,
                title="Сохранить сравнение в Excel",
                defaultextension=".xlsx",
                initialfile=f"Compare_{safe_a}_vs_{safe_b}.xlsx",
                filetypes=[("Excel files", "*.xlsx")],
            )
            if not xlsx_p:
                return
            df_c = pd.DataFrame(cmp_export_rows)
            try:
                df_c.to_excel(xlsx_p, index=False)
            except ImportError as e:
                messagebox.showerror("Ошибка Excel", f"Нужен openpyxl: {e}", parent=win)
                return
            csv_p = os.path.splitext(xlsx_p)[0] + ".csv"
            df_c.to_csv(csv_p, index=False, sep=";", encoding="cp1251", errors="replace")
            messagebox.showinfo("Сохранено", f"Файлы сохранены:\n{xlsx_p}\n{csv_p}", parent=win)

        tk.Button(
            top,
            text="💾 Сохранить сравнение в Excel и CSV",
            bg="#3ba55c",
            fg="white",
            font=("Arial", 9, "bold"),
            padx=12,
            pady=4,
            command=save_cmp_excel,
        ).pack(side=tk.RIGHT)

        frame = tk.Frame(win, bg="#282b30")
        frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        cols = ("section", "col_a", "col_b", "note")
        tree = ttk.Treeview(frame, columns=cols, show="headings", height=24)
        vsb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        tree.heading("section", text="Блок / Показатель")
        tree.heading("col_a", text=f"Команда А: {rep_a['team']}")
        tree.heading("col_b", text=f"Команда Б: {rep_b['team']}")
        tree.heading("note", text="Разница / Текстовое пояснение")
        tree.column("section", width=230, anchor="w")
        tree.column("col_a", width=360, anchor="w")
        tree.column("col_b", width=360, anchor="w")
        tree.column("note", width=270, anchor="w")

        def add_row(sec, va, vb, nt=""):
            tree.insert("", tk.END, values=(sec, va, vb, nt))
            cmp_export_rows.append({
                "Блок / Показатель": sec,
                f"Команда А ({rep_a['team']})": va,
                f"Команда Б ({rep_b['team']})": vb,
                "Разница / Текстовое пояснение": nt,
            })

        add_row(f"=== 1. ТРИ ПОСЛЕДНИЕ ИГРЫ: {rep_a['team'].upper()} ===", "", "", "Индивидуальный разбор каждого матча")
        for m in rep_a["matches"]:
            top_m = ", ".join(m["matched_analogs"][:2]) if m["matched_analogs"] else "нет совпадений >=70%"
            add_row(
                f"{rep_a['team']} — Матч {m['idx']} ({m['date']})",
                self._describe_match_style(m),
                "—",
                f"Близкие аналоги: {top_m}",
            )

        add_row(f"=== 2. ТРИ ПОСЛЕДНИЕ ИГРЫ: {rep_b['team'].upper()} ===", "", "", "Индивидуальный разбор каждого матча")
        for m in rep_b["matches"]:
            top_m = ", ".join(m["matched_analogs"][:2]) if m["matched_analogs"] else "нет совпадений >=70%"
            add_row(
                f"{rep_b['team']} — Матч {m['idx']} ({m['date']})",
                "—",
                self._describe_match_style(m),
                f"Близкие аналоги: {top_m}",
            )

        add_row("=== 3. ИТОГОВЫЕ КОМАНДЫ-АНАЛОГИ (ПОМАТЧЕВО) ===", "", "", "Природа схожести и стабильность эталонов")
        for an in rep_a["analogs"]:
            add_row(
                f"Аналог {rep_a['team']}: {an['team']} ({an['date']})",
                self._describe_analog(an),
                "—",
                f"Итоговое совпадение: {an['total_pct']:.1f}%",
            )
        if not rep_a["analogs"]:
            add_row(f"Аналоги {rep_a['team']}", "Нет матчей выше порога 70%", "—", "")

        for an in rep_b["analogs"]:
            add_row(
                f"Аналог {rep_b['team']}: {an['team']} ({an['date']})",
                "—",
                self._describe_analog(an),
                f"Итоговое совпадение: {an['total_pct']:.1f}%",
            )
        if not rep_b["analogs"]:
            add_row(f"Аналоги {rep_b['team']}", "—", "Нет матчей выше порога 70%", "")

        add_row("=== 4. СВОДНЫЕ СРЕДНИЕ И ТЕКСТОВЫЙ ВЫВОД ===", "", "", "Сравнение за серию из 3 матчей")
        d_poss = rep_a["avg_poss"] - rep_b["avg_poss"]
        d_shots = rep_a["avg_shots"] - rep_b["avg_shots"]
        d_line = rep_a["avg_line"] - rep_b["avg_line"]

        add_row(
            "Среднее владение мячом (%)",
            f"{rep_a['avg_poss']:.0f}%",
            f"{rep_b['avg_poss']:.0f}%",
            f"Перевес по контролю мяча у {rep_a['team'] if d_poss >= 0 else rep_b['team']} (+{abs(d_poss):.0f}%)",
        )
        add_row(
            "Среднее число ударов за игру",
            f"{rep_a['avg_shots']:.0f}",
            f"{rep_b['avg_shots']:.0f}",
            f"Больше бьёт по воротам {rep_a['team'] if d_shots >= 0 else rep_b['team']} (+{abs(d_shots):.0f} уд.)",
        )
        add_row(
            "Средняя высота линии (м)",
            f"{rep_a['avg_line']:.1f} м",
            f"{rep_b['avg_line']:.1f} м",
            f"Разница высоты блока: {abs(d_line):.1f} м",
        )
        add_row(
            "Общая стабильность рисунка",
            rep_a["overall_stability"],
            rep_b["overall_stability"],
            f"Совпадений с аналогами: {len(rep_a['analogs'])} у {rep_a['team']} против {len(rep_b['analogs'])} у {rep_b['team']}",
        )

        common_analogs = sorted(
            {a["team"] for a in rep_a["analogs"]}.intersection({b["team"] for b in rep_b["analogs"]})
        )
        common_txt = ", ".join(common_analogs) if common_analogs else "пересечений по клубам-аналогам нет (разные тактические группы)"

        ser3_a = sum(1 for a in rep_a["analogs"] if a["match_count"] == 3)
        ser3_b = sum(1 for b in rep_b["analogs"] if b["match_count"] == 3)

        add_row(
            "ВЫВОД 1: Территория и темп",
            f"{rep_a['team']} играет с линией {rep_a['avg_line']:.1f}м и владением {rep_a['avg_poss']:.0f}%",
            f"{rep_b['team']} играет с линией {rep_b['avg_line']:.1f}м и владением {rep_b['avg_poss']:.0f}%",
            "Контраст высокого прессинга против закрытого низкого блока" if abs(d_line) >= 6.0 else "Близкая высота расположения команд на поле",
        )
        add_row(
            "ВЫВОД 2: Сила подтверждённых аналогов",
            f"Серий 3/3: {ser3_a} (всего совпадений: {len(rep_a['analogs'])})",
            f"Серий 3/3: {ser3_b} (всего совпадений: {len(rep_b['analogs'])})",
            f"Общие аналоги: {common_txt}",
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
