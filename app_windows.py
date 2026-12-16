"""Windows desktop app for comparing StatsBomb and local football match data."""

from __future__ import annotations

import csv
import gc
import json
import math
import queue
import threading
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import matplotlib

matplotlib.use("TkAgg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.patches import Circle, Rectangle


COMPETITIONS_URL = (
    "https://raw.githubusercontent.com/statsbomb/open-data/master/data/"
    "competitions.json"
)
MATCHES_URL = (
    "https://raw.githubusercontent.com/statsbomb/open-data/master/data/"
    "matches/{competition_id}/{season_id}.json"
)
EVENTS_URL = (
    "https://raw.githubusercontent.com/statsbomb/open-data/master/data/"
    "events/{match_id}.json"
)
POSITIONS = ("GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST")
POSITION_INDEX = {position: index for index, position in enumerate(POSITIONS)}
FIELD_LENGTH = 105.0
FIELD_WIDTH = 68.0
REQUEST_HEADERS = {"User-Agent": "football-tactics-analyzer/1.0"}


def fetch_json(url: str) -> object:
    request = urllib.request.Request(url, headers=REQUEST_HEADERS)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Не удалось загрузить данные:\n{url}\n\n{exc}") from exc


def _position_code(name: object, x: float, y: float) -> str:
    raw = str(name or "").strip().casefold()
    exact = {
        "goalkeeper": "GK",
        "goal keeper": "GK",
        "right back": "RB",
        "right wing back": "RB",
        "left back": "LB",
        "left wing back": "LB",
        "right center back": "CB",
        "left center back": "CB",
        "center back": "CB",
        "centre back": "CB",
        "right defensive midfield": "RM",
        "left defensive midfield": "LM",
        "center defensive midfield": "CM",
        "centre defensive midfield": "CM",
        "right midfield": "RM",
        "left midfield": "LM",
        "center midfield": "CM",
        "centre midfield": "CM",
        "right attacking midfield": "RM",
        "left attacking midfield": "LM",
        "center attacking midfield": "CM",
        "centre attacking midfield": "CM",
        "right wing": "RW",
        "left wing": "LW",
        "center forward": "ST",
        "centre forward": "ST",
        "striker": "ST",
        "secondary striker": "ST",
    }
    normalized = raw.upper()
    if normalized in POSITION_INDEX:
        return normalized
    if raw in exact:
        return exact[raw]

    flank = "L" if y < FIELD_WIDTH / 3 else "R" if y > FIELD_WIDTH * 2 / 3 else "C"
    if x < 12:
        return "GK"
    if x < 35:
        return {"L": "LB", "C": "CB", "R": "RB"}[flank]
    if x < 66:
        return {"L": "LM", "C": "CM", "R": "RM"}[flank]
    return {"L": "LW", "C": "ST", "R": "RW"}[flank]


def _empty_profile() -> dict:
    return {
        "heat": np.zeros((len(POSITIONS), 6, 4), dtype=np.float64),
        "position_events": np.zeros(len(POSITIONS), dtype=np.float64),
        "x_sum": 0.0,
        "events": 0,
        "passes": 0,
        "shots": 0,
        "left": 0,
        "center": 0,
        "right": 0,
    }


def _add_observation(profile: dict, position: str, x: float, y: float, event: str) -> None:
    index = POSITION_INDEX[position]
    column = min(5, max(0, int(x / FIELD_LENGTH * 6)))
    row = min(3, max(0, int(y / FIELD_WIDTH * 4)))
    profile["heat"][index, column, row] += 1
    profile["position_events"][index] += 1
    profile["events"] += 1
    profile["x_sum"] += x
    if y < FIELD_WIDTH / 3:
        profile["left"] += 1
    elif y > FIELD_WIDTH * 2 / 3:
        profile["right"] += 1
    else:
        profile["center"] += 1
    lowered = event.casefold()
    if "pass" in lowered:
        profile["passes"] += 1
    if "shot" in lowered:
        profile["shots"] += 1


def statsbomb_profile(events: list, team_name: str, is_home: bool) -> dict:
    profile = _empty_profile()
    for event in events:
        team = (event.get("team") or {}).get("name")
        player = event.get("player")
        location = event.get("location")
        if team != team_name or not player or not isinstance(location, list) or len(location) < 2:
            continue
        try:
            raw_x, raw_y = float(location[0]), float(location[1])
        except (TypeError, ValueError):
            continue
        if not (0 <= raw_x <= 120 and 0 <= raw_y <= 80):
            continue

        period = event.get("period", 1)
        attacks_right = (is_home == (int(period or 1) % 2 == 1))
        if not attacks_right:
            raw_x, raw_y = 120 - raw_x, 80 - raw_y
        x, y = raw_x * FIELD_LENGTH / 120, raw_y * FIELD_WIDTH / 80
        position_name = (player.get("position") or {}).get("name", "")
        position = _position_code(position_name, x, y)
        event_name = (event.get("type") or {}).get("name", "")
        _add_observation(profile, position, x, y, event_name)
    return profile


def local_csv_profiles(path: str) -> dict:
    """Read one local tracking CSV as a stream and return small per-team profiles."""
    profiles = defaultdict(_empty_profile)
    with open(path, newline="", encoding="utf-8-sig") as file:
        sample = file.read(4096)
        file.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(file, dialect=dialect)
        if not reader.fieldnames:
            raise ValueError(f"В файле нет заголовка CSV: {path}")
        names = {name.strip().casefold(): name for name in reader.fieldnames if name}

        def find(*choices: str) -> str | None:
            return next((names[key] for key in choices if key in names), None)

        team_column = find("team", "team_name")
        x_column = find("field_x", "x", "field_x_m")
        y_column = find("field_y", "y", "field_y_m")
        if not team_column or not x_column or not y_column:
            raise ValueError(
                f"{Path(path).name}: нужны столбцы team, field_x и field_y "
                "(координаты в метрах на поле 105 × 68)."
            )
        position_column = find("position", "position_code")
        event_column = find("event", "event_type", "type")
        for row in reader:
            team = (row.get(team_column) or "").strip()
            if not team:
                continue
            try:
                x, y = float(row[x_column]), float(row[y_column])
            except (TypeError, ValueError):
                continue
            if not (math.isfinite(x) and math.isfinite(y) and 0 <= x <= 105 and 0 <= y <= 68):
                continue
            event = row.get(event_column, "") if event_column else ""
            position = _position_code(
                row.get(position_column, "") if position_column else "", x, y
            )
            _add_observation(profiles[team], position, x, y, str(event or ""))
    profiles = {
        team: profile for team, profile in profiles.items() if profile["events"] > 0
    }
    if not profiles:
        raise ValueError(f"В CSV не найдено ни одной строки с командой и координатами: {path}")
    return dict(profiles)


def combine_profiles(profiles: list[dict]) -> dict:
    combined = _empty_profile()
    position_match_counts = np.zeros(len(POSITIONS), dtype=np.float64)
    average_x_values = []
    flank_profiles = []
    for profile in profiles:
        combined["position_events"] += profile["position_events"]
        for key in ("x_sum", "events", "passes", "shots", "left", "center", "right"):
            combined[key] += profile[key]
        if profile["events"]:
            average_x_values.append(profile["x_sum"] / profile["events"])
            flank_profiles.append(
                np.array(
                    [profile["left"], profile["center"], profile["right"]],
                    dtype=np.float64,
                )
                / profile["events"]
            )
        for index, event_count in enumerate(profile["position_events"]):
            if event_count:
                combined["heat"][index] += profile["heat"][index] / event_count
                position_match_counts[index] += 1
    match_count = len(profiles)
    for index, observed_matches in enumerate(position_match_counts):
        if observed_matches:
            combined["heat"][index] /= observed_matches
    combined["avg_x"] = float(np.mean(average_x_values)) if average_x_values else 0.0
    combined["flanks"] = (
        np.mean(flank_profiles, axis=0)
        if flank_profiles
        else np.zeros(3, dtype=np.float64)
    )
    combined["touches_per_match"] = combined["events"] / match_count
    combined["passes_per_match"] = combined["passes"] / match_count
    combined["shots_per_match"] = combined["shots"] / match_count
    combined["matches"] = match_count
    return combined


def compare_profiles(reference: dict, candidate: dict) -> dict:
    position_scores = {}
    for index, position in enumerate(POSITIONS):
        left = reference["heat"][index].ravel()
        right = candidate["heat"][index].ravel()
        left_norm, right_norm = np.linalg.norm(left), np.linalg.norm(right)
        if left_norm == 0 and right_norm == 0:
            score = 1.0
        elif left_norm == 0 or right_norm == 0:
            score = 0.0
        else:
            score = float(np.dot(left, right) / (left_norm * right_norm))
        position_scores[position] = score * 100
    heat_similarity = float(np.mean(list(position_scores.values())))

    reference_stats = np.array(
        [
            reference["avg_x"] / FIELD_LENGTH,
            *reference["flanks"],
            reference["touches_per_match"] / 1000,
            reference["passes_per_match"] / 1000,
            reference["shots_per_match"] / 100,
        ]
    )
    candidate_stats = np.array(
        [
            candidate["avg_x"] / FIELD_LENGTH,
            *candidate["flanks"],
            candidate["touches_per_match"] / 1000,
            candidate["passes_per_match"] / 1000,
            candidate["shots_per_match"] / 100,
        ]
    )
    scale = np.maximum(np.maximum(np.abs(reference_stats), np.abs(candidate_stats)), 0.01)
    statistic_similarity = float(
        np.mean(np.clip(1 - np.abs(reference_stats - candidate_stats) / scale, 0, 1))
        * 100
    )
    return {
        "score": heat_similarity * 0.6 + statistic_similarity * 0.4,
        "heat_similarity": heat_similarity,
        "statistic_similarity": statistic_similarity,
        "positions": position_scores,
    }


class FootballTacticsApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Football Tactics Analyzer")
        self.root.geometry("1280x850")
        self.root.minsize(1000, 700)
        self.root.configure(bg="#18212b")
        self.tasks: queue.Queue = queue.Queue()
        self.busy = False
        self.competition_options: dict[str, dict] = {}
        self.matches: list[dict] = []
        self.local_matches: list[dict] = []
        self.local_counter = 0
        self.team_widgets: list[tuple[ttk.Combobox, tk.Listbox]] = []
        self.results: list[dict] = []
        self._configure_style()
        self._build_ui()
        self.root.after(100, self._poll_tasks)
        self.root.after(250, self.load_competitions)

    def _configure_style(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#18212b")
        style.configure("TLabel", background="#18212b", foreground="#ecf0f1")
        style.configure("TButton", padding=7)
        style.configure("TNotebook", background="#18212b", borderwidth=0)
        style.configure(
            "TNotebook.Tab", padding=(14, 8), background="#2a3745", foreground="white"
        )
        style.map("TNotebook.Tab", background=[("selected", "#3973a5")])
        style.configure(
            "Treeview",
            background="#23313f",
            foreground="#f2f4f6",
            fieldbackground="#23313f",
            rowheight=27,
        )
        style.configure("Treeview.Heading", background="#304456", foreground="white")

    def _build_ui(self) -> None:
        header = ttk.Frame(self.root, padding=(16, 12))
        header.pack(fill="x")
        ttk.Label(
            header,
            text="FOOTBALL TACTICS ANALYZER",
            font=("Segoe UI", 17, "bold"),
        ).pack(side="left")
        self.status_var = tk.StringVar(value="Загрузка каталога StatsBomb…")
        ttk.Label(header, textvariable=self.status_var).pack(side="right")

        toolbar = ttk.Frame(self.root, padding=(16, 0, 16, 10))
        toolbar.pack(fill="x")
        ttk.Label(toolbar, text="Соревнование / сезон:").pack(side="left", padx=(0, 8))
        self.competition_combo = ttk.Combobox(toolbar, state="readonly", width=48)
        self.competition_combo.pack(side="left")
        self.competition_combo.bind("<<ComboboxSelected>>", self._competition_changed)
        self.refresh_button = ttk.Button(
            toolbar, text="Загрузить матчи", command=self.load_matches
        )
        self.refresh_button.pack(side="left", padx=8)
        ttk.Button(toolbar, text="Импортировать CSV…", command=self.import_csv).pack(
            side="left"
        )

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        self.main_tab = ttk.Frame(self.notebook, padding=16)
        self.candidates_tab = ttk.Frame(self.notebook, padding=16)
        self.results_tab = ttk.Frame(self.notebook, padding=12)
        self.notebook.add(self.main_tab, text="1. Основная команда")
        self.notebook.add(self.candidates_tab, text="2. Пять кандидатов")
        self.notebook.add(self.results_tab, text="3. ТОП-3 и отчет")
        self._build_main_tab()
        self._build_candidates_tab()
        self._build_results_tab()

    def _build_main_tab(self) -> None:
        ttk.Label(
            self.main_tab,
            text="Выберите команду и ровно три матча из доступных в выбранном сезоне.",
            font=("Segoe UI", 11),
        ).pack(anchor="w", pady=(0, 10))
        ttk.Label(self.main_tab, text="Основная команда:").pack(anchor="w")
        self.main_team_combo = ttk.Combobox(self.main_tab, state="readonly", width=55)
        self.main_team_combo.pack(anchor="w", pady=(4, 12))
        self.main_team_combo.bind("<<ComboboxSelected>>", self._main_team_changed)
        ttk.Label(self.main_tab, text="Последние матчи (выберите 3):").pack(anchor="w")
        holder = ttk.Frame(self.main_tab)
        holder.pack(fill="both", expand=True, pady=(5, 0))
        self.main_match_list = tk.Listbox(
            holder,
            selectmode=tk.EXTENDED,
            height=16,
            bg="#23313f",
            fg="white",
            selectbackground="#3973a5",
            activestyle="none",
            font=("Segoe UI", 10),
        )
        self.main_match_list.pack(side="left", fill="both", expand=True)
        scrollbar = ttk.Scrollbar(holder, orient="vertical", command=self.main_match_list.yview)
        scrollbar.pack(side="right", fill="y")
        self.main_match_list.configure(yscrollcommand=scrollbar.set)

    def _build_candidates_tab(self) -> None:
        ttk.Label(
            self.candidates_tab,
            text="Задайте пять разных команд и выберите по три матча для каждой.",
            font=("Segoe UI", 11),
        ).pack(anchor="w", pady=(0, 10))
        grid = ttk.Frame(self.candidates_tab)
        grid.pack(fill="both", expand=True)
        self.team_widgets.clear()
        for index in range(5):
            frame = ttk.LabelFrame(grid, text=f"Кандидат {index + 1}", padding=8)
            frame.grid(
                row=index // 2,
                column=index % 2,
                sticky="nsew",
                padx=(0, 10) if index % 2 == 0 else (0, 0),
                pady=(0, 9),
            )
            team_combo = ttk.Combobox(frame, state="readonly", width=40)
            team_combo.pack(fill="x", pady=(0, 5))
            holder = ttk.Frame(frame)
            holder.pack(fill="both", expand=True)
            match_list = tk.Listbox(
                holder,
                selectmode=tk.EXTENDED,
                height=5,
                bg="#23313f",
                fg="white",
                selectbackground="#3973a5",
                activestyle="none",
                font=("Segoe UI", 9),
            )
            match_list.pack(side="left", fill="both", expand=True)
            scroll = ttk.Scrollbar(holder, orient="vertical", command=match_list.yview)
            scroll.pack(side="right", fill="y")
            match_list.configure(yscrollcommand=scroll.set)
            team_combo.bind(
                "<<ComboboxSelected>>",
                lambda _event, i=index: self._candidate_team_changed(i),
            )
            self.team_widgets.append((team_combo, match_list))
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)
        for row in range(3):
            grid.rowconfigure(row, weight=1)

    def _build_results_tab(self) -> None:
        toolbar = ttk.Frame(self.results_tab)
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(
            toolbar, text="РАССЧИТАТЬ ТОП-3", command=self.calculate
        ).pack(side="left")
        self.export_button = ttk.Button(
            toolbar, text="Экспортировать Excel и CSV…", command=self.export_report, state="disabled"
        )
        self.export_button.pack(side="left", padx=8)

        content = ttk.Panedwindow(self.results_tab, orient="vertical")
        content.pack(fill="both", expand=True)
        upper = ttk.Frame(content)
        lower = ttk.Frame(content)
        content.add(upper, weight=1)
        content.add(lower, weight=3)
        columns = ("rank", "team", "score", "heat", "stats")
        self.result_tree = ttk.Treeview(upper, columns=columns, show="headings", height=4)
        headings = {
            "rank": ("Место", 70),
            "team": ("Команда", 260),
            "score": ("Индекс", 110),
            "heat": ("Тепловые карты", 145),
            "stats": ("Статистика", 130),
        }
        for column, (heading, width) in headings.items():
            self.result_tree.heading(column, text=heading)
            self.result_tree.column(column, width=width, anchor="center")
        self.result_tree.pack(fill="x", expand=False)
        self.result_tree.bind("<<TreeviewSelect>>", self._show_result)

        self.details_var = tk.StringVar(value="Результаты сравнения появятся здесь.")
        ttk.Label(lower, textvariable=self.details_var, justify="left").pack(
            anchor="w", pady=(0, 6)
        )
        self.figure = plt.Figure(figsize=(11, 4.7), dpi=85, facecolor="#18212b")
        self.canvas = FigureCanvasTkAgg(self.figure, master=lower)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)

    def _set_status(self, text: str) -> None:
        self.status_var.set(text)

    def _run_task(self, label: str, function, on_success) -> None:
        if self.busy:
            return
        self.busy = True
        self._set_status(label)

        def worker() -> None:
            try:
                result = function()
                self.tasks.put(("success", result, on_success))
            except Exception as exc:
                self.tasks.put(("error", str(exc), None))

        threading.Thread(target=worker, daemon=True).start()

    def _poll_tasks(self) -> None:
        try:
            while True:
                kind, payload, callback = self.tasks.get_nowait()
                self.busy = False
                if kind == "success":
                    self._set_status("Готово")
                    callback(payload)
                else:
                    self._set_status("Ошибка")
                    messagebox.showerror("Football Tactics Analyzer", payload, parent=self.root)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_tasks)

    def load_competitions(self) -> None:
        self._run_task(
            "Загрузка списка соревнований…",
            lambda: fetch_json(COMPETITIONS_URL),
            self._competitions_loaded,
        )

    def _competitions_loaded(self, data: list) -> None:
        self.competition_options.clear()
        for item in data:
            for season in item.get("seasons", []):
                label = (
                    f"{item.get('competition_name', 'Соревнование')} — "
                    f"{season.get('season_name', 'Сезон')}"
                )
                self.competition_options[label] = {
                    "competition_id": item["competition_id"],
                    "season_id": season["season_id"],
                }
        choices = list(self.competition_options)
        self.competition_combo["values"] = choices
        if choices:
            self.competition_combo.current(0)
            self.load_matches()

    def _competition_changed(self, _event=None) -> None:
        self.load_matches()

    def load_matches(self) -> None:
        label = self.competition_combo.get()
        selected = self.competition_options.get(label)
        if not selected:
            return
        url = MATCHES_URL.format(
            competition_id=selected["competition_id"],
            season_id=selected["season_id"],
        )
        self._run_task("Загрузка списка матчей…", lambda: fetch_json(url), self._matches_loaded)

    def _matches_loaded(self, data: list) -> None:
        matches = []
        for item in data:
            home = (item.get("home_team") or {}).get("home_team_name", "Home")
            away = (item.get("away_team") or {}).get("away_team_name", "Away")
            match_date = str(item.get("match_date") or "Дата неизвестна")
            matches.append(
                {
                    "id": str(item["match_id"]),
                    "date": match_date,
                    "home": home,
                    "away": away,
                    "label": f"{match_date} | {home} — {away}",
                    "source": "statsbomb",
                }
            )
        self.matches = sorted(matches, key=lambda match: match["date"], reverse=True)
        self._refresh_team_choices()

    def _refresh_team_choices(self) -> None:
        teams = sorted(
            {team for match in self.matches + self.local_matches for team in (match["home"], match["away"])}
        )
        for combo in [self.main_team_combo, *(item[0] for item in self.team_widgets)]:
            old = combo.get()
            combo["values"] = teams
            if old in teams:
                combo.set(old)
            elif teams:
                combo.current(0)
        self._refresh_match_lists()

    def _matches_for_team(self, team: str) -> list[dict]:
        return [
            match
            for match in self.matches + self.local_matches
            if team in (match["home"], match["away"])
        ]

    def _fill_match_list(self, widget: tk.Listbox, team: str) -> None:
        widget.delete(0, tk.END)
        matches = self._matches_for_team(team)
        for match in matches:
            widget.insert(tk.END, match["label"])

    def _refresh_match_lists(self) -> None:
        self._fill_match_list(self.main_match_list, self.main_team_combo.get())
        for combo, match_list in self.team_widgets:
            self._fill_match_list(match_list, combo.get())

    def _main_team_changed(self, _event=None) -> None:
        self._fill_match_list(self.main_match_list, self.main_team_combo.get())

    def _candidate_team_changed(self, index: int) -> None:
        combo, match_list = self.team_widgets[index]
        self._fill_match_list(match_list, combo.get())

    def import_csv(self) -> None:
        paths = filedialog.askopenfilenames(
            parent=self.root,
            title="Выберите CSV-файлы матчей",
            filetypes=(("CSV files", "*.csv"), ("All files", "*.*")),
        )
        if not paths:
            return

        def read_files() -> list[dict]:
            imported = []
            for path in paths:
                team_profiles = local_csv_profiles(path)
                self.local_counter += 1
                date_label = Path(path).stem
                teams = sorted(team_profiles)
                for team in teams:
                    imported.append(
                        {
                            "id": f"local-{self.local_counter}-{team}",
                            "date": date_label,
                            "home": team,
                            "away": "",
                            "label": f"CSV · {date_label} · {team}",
                            "source": "local",
                            "profiles": team_profiles,
                            "file": str(path),
                        }
                    )
            return imported

        self._run_task("Импорт локальных CSV…", read_files, self._local_files_loaded)

    def _local_files_loaded(self, imported: list[dict]) -> None:
        self.local_matches.extend(imported)
        self._refresh_team_choices()

    def _selected_matches(self, widget: tk.Listbox, team: str) -> list[dict]:
        selected = list(widget.curselection())
        if len(selected) != 3:
            raise ValueError(f"Для команды «{team}» выберите ровно 3 матча.")
        matches = self._matches_for_team(team)
        return [matches[index] for index in selected]

    def calculate(self) -> None:
        if self.busy:
            return
        try:
            main_team = self.main_team_combo.get()
            if not main_team:
                raise ValueError("Загрузите каталог и выберите основную команду.")
            reference_matches = self._selected_matches(self.main_match_list, main_team)
            candidate_selections = []
            candidate_names = []
            for combo, match_list in self.team_widgets:
                team = combo.get()
                if not team:
                    raise ValueError("Выберите все пять команд-кандидатов.")
                candidate_names.append(team)
                candidate_selections.append((team, self._selected_matches(match_list, team)))
            if len(set(candidate_names)) != 5 or main_team in candidate_names:
                raise ValueError("Нужны пять разных кандидатов, отличных от основной команды.")
        except ValueError as exc:
            messagebox.showwarning("Проверьте выбор", str(exc), parent=self.root)
            return

        all_matches = reference_matches + [
            match for _team, selected in candidate_selections for match in selected
        ]
        unique_ids = [match["id"] for match in all_matches]
        if len(set(unique_ids)) != len(unique_ids):
            messagebox.showwarning(
                "Проверьте выбор",
                "Один и тот же матч не должен повторяться в сравниваемых профилях.",
                parent=self.root,
            )
            return

        def analyze() -> list[dict]:
            profile_cache: dict[tuple[str, str], dict] = {}

            def team_profile(team: str, selected_matches: list[dict]) -> dict:
                profiles = []
                for match in selected_matches:
                    cache_key = (match["id"], team)
                    if cache_key not in profile_cache:
                        if match["source"] == "local":
                            profile_cache[cache_key] = match["profiles"][team]
                        else:
                            payload = fetch_json(EVENTS_URL.format(match_id=match["id"]))
                            profile_cache[cache_key] = statsbomb_profile(
                                payload, team, team == match["home"]
                            )
                            del payload
                            gc.collect()
                        if profile_cache[cache_key]["events"] == 0:
                            raise ValueError(
                                f"В матче «{match['label']}» нет координатных событий "
                                f"для команды «{team}»."
                            )
                    profiles.append(profile_cache[cache_key])
                return combine_profiles(profiles)

            reference = team_profile(main_team, reference_matches)
            results = []
            for team, selected in candidate_selections:
                candidate = team_profile(team, selected)
                comparison = compare_profiles(reference, candidate)
                results.append(
                    {
                        "team": team,
                        "profile": candidate,
                        "comparison": comparison,
                    }
                )
            results.sort(key=lambda result: result["comparison"]["score"], reverse=True)
            return reference, results[:3]

        self._run_task("Анализ 18 матчей…", analyze, self._results_loaded)

    def _results_loaded(self, payload: tuple[dict, list[dict]]) -> None:
        self.reference_profile, results = payload
        self.results = results
        for item in self.result_tree.get_children():
            self.result_tree.delete(item)
        for rank, result in enumerate(results, start=1):
            comparison = result["comparison"]
            self.result_tree.insert(
                "",
                "end",
                iid=str(rank - 1),
                values=(
                    rank,
                    result["team"],
                    f'{comparison["score"]:.1f}%',
                    f'{comparison["heat_similarity"]:.1f}%',
                    f'{comparison["statistic_similarity"]:.1f}%',
                ),
            )
        if results:
            self.result_tree.selection_set("0")
            self._show_result()
        self.export_button.configure(state="normal")
        self.notebook.select(self.results_tab)

    def _show_result(self, _event=None) -> None:
        selection = self.result_tree.selection()
        if not selection or not self.results:
            return
        result = self.results[int(selection[0])]
        profile = result["profile"]
        comparison = result["comparison"]
        flank = profile["flanks"]
        self.details_var.set(
            f'{result["team"]} — схожесть по позициям (60%): '
            f'{comparison["heat_similarity"]:.1f}% | '
            f'статистические метрики (40%): {comparison["statistic_similarity"]:.1f}%\n'
            f'Средняя высота: {profile["avg_x"]:.1f} м | '
            f'Фланги Л/Ц/П: {flank[0] * 100:.0f}% / {flank[1] * 100:.0f}% / '
            f'{flank[2] * 100:.0f}% | Касания/матч: {profile["touches_per_match"]:.0f} | '
            f'Пасы/матч: {profile["passes_per_match"]:.0f} | '
            f'Удары/матч: {profile["shots_per_match"]:.1f}\n'
            + "По позициям: "
            + "  ".join(
                f"{position} {comparison['positions'][position]:.0f}%"
                for position in POSITIONS
            )
        )
        self._draw_overlay(profile, comparison, result["team"])

    def _draw_overlay(self, profile: dict, comparison: dict, team: str) -> None:
        self.figure.clear()
        base_profile = getattr(self, "reference_profile", None)
        if base_profile is None:
            self.figure.text(0.5, 0.5, "Нет эталонного профиля", color="white", ha="center")
            self.canvas.draw_idle()
            return
        red_map = LinearSegmentedColormap.from_list("base", ["#202a34", "#ff5148"])
        blue_map = LinearSegmentedColormap.from_list("candidate", ["#202a34", "#38a9ff"])
        axes = self.figure.subplots(2, 5).ravel()
        for index, (axis, position) in enumerate(zip(axes, POSITIONS)):
            axis.set_facecolor("#263746")
            axis.imshow(
                base_profile["heat"][index].T,
                origin="lower",
                extent=(0, FIELD_LENGTH, 0, FIELD_WIDTH),
                cmap=red_map,
                alpha=0.62,
                interpolation="nearest",
                aspect="auto",
            )
            axis.imshow(
                profile["heat"][index].T,
                origin="lower",
                extent=(0, FIELD_LENGTH, 0, FIELD_WIDTH),
                cmap=blue_map,
                alpha=0.55,
                interpolation="nearest",
                aspect="auto",
            )
            axis.add_patch(
                Rectangle((0, 0), FIELD_LENGTH, FIELD_WIDTH, fill=False, edgecolor="#e8ecef", linewidth=0.6)
            )
            axis.axvline(FIELD_LENGTH / 2, color="#e8ecef", linewidth=0.35)
            axis.add_patch(Circle((FIELD_LENGTH / 2, FIELD_WIDTH / 2), 9.15, fill=False, edgecolor="#e8ecef", linewidth=0.35))
            axis.set_xlim(0, FIELD_LENGTH)
            axis.set_ylim(0, FIELD_WIDTH)
            axis.set_xticks([])
            axis.set_yticks([])
            axis.set_title(
                f"{position} · {comparison['positions'][position]:.0f}%",
                color="white",
                fontsize=8,
            )
        self.figure.suptitle(
            f"Наложение тепловых карт: основная команда (красный) / {team} (синий)",
            color="white",
            fontsize=10,
        )
        self.figure.tight_layout(rect=(0, 0, 1, 0.94))
        self.canvas.draw_idle()
        plt.close("all")

    def export_report(self) -> None:
        if not self.results:
            return
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="Экспортировать отчет",
            defaultextension=".xlsx",
            filetypes=(("Excel workbook", "*.xlsx"), ("CSV", "*.csv")),
            initialfile="football_tactics_top3.xlsx",
        )
        if not path:
            return
        rows = []
        for rank, result in enumerate(self.results, start=1):
            comparison = result["comparison"]
            row = {
                "rank": rank,
                "team": result["team"],
                "score_percent": round(comparison["score"], 2),
                "heat_similarity_percent": round(comparison["heat_similarity"], 2),
                "statistic_similarity_percent": round(comparison["statistic_similarity"], 2),
                "avg_x_m": round(result["profile"]["avg_x"], 2),
                "touches_per_match": round(result["profile"]["touches_per_match"], 2),
                "passes_per_match": round(result["profile"]["passes_per_match"], 2),
                "shots_per_match": round(result["profile"]["shots_per_match"], 2),
                "left_activity_percent": round(result["profile"]["flanks"][0] * 100, 2),
                "center_activity_percent": round(result["profile"]["flanks"][1] * 100, 2),
                "right_activity_percent": round(result["profile"]["flanks"][2] * 100, 2),
            }
            row.update(
                {
                    f"{position}_similarity_percent": round(
                        comparison["positions"][position], 2
                    )
                    for position in POSITIONS
                }
            )
            rows.append(row)
        try:
            if path.casefold().endswith(".csv"):
                self._write_csv(path, rows)
                self._write_xlsx(str(Path(path).with_suffix(".xlsx")), rows)
            else:
                self._write_xlsx(path, rows)
                self._write_csv(str(Path(path).with_suffix(".csv")), rows)
        except (OSError, ImportError, ValueError) as exc:
            messagebox.showerror("Ошибка экспорта", str(exc), parent=self.root)
            return
        messagebox.showinfo(
            "Экспорт завершен",
            "Сохранены отчет Excel и CSV в выбранной папке.",
            parent=self.root,
        )

    @staticmethod
    def _write_csv(path: str, rows: list[dict]) -> None:
        with open(path, "w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]), delimiter=";")
            writer.writeheader()
            writer.writerows(rows)

    @staticmethod
    def _write_xlsx(path: str, rows: list[dict]) -> None:
        try:
            from openpyxl import Workbook
        except ImportError as exc:
            raise ImportError("Для экспорта Excel установите openpyxl.") from exc
        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("TOP-3")
        sheet.append(list(rows[0]))
        for row in rows:
            sheet.append([row[key] for key in rows[0]])
        workbook.save(path)


def main() -> None:
    root = tk.Tk()
    FootballTacticsApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
