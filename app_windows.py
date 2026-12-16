"""Windows desktop app for comparing football team tactical profiles."""

from __future__ import annotations

import csv
import json
import math
import queue
import threading
from collections import defaultdict
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

import matplotlib

matplotlib.use("TkAgg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
from matplotlib.patches import Circle, Rectangle
import numpy as np
import requests


OPEN_DATA = "https://raw.githubusercontent.com/statsbomb/open-data/master/data"
POSITIONS = ("GK", "LB", "CB", "RB", "LM", "CM", "RM", "LW", "RW", "ST")
POSITION_INDEX = {position: index for index, position in enumerate(POSITIONS)}
HEADERS = {"User-Agent": "football-tactics-analyzer/1.0"}
METRICS = (
    "avg_x",
    "left_activity",
    "center_activity",
    "right_activity",
    "shots_per_match",
    "touches_per_match",
)


def _get_json(url: str) -> object:
    response = requests.get(url, headers=HEADERS, timeout=(10, 30))
    response.raise_for_status()
    return response.json()


def load_competitions() -> list[dict]:
    records = _get_json(f"{OPEN_DATA}/competitions.json")
    return sorted(
        records,
        key=lambda item: (
            str(item.get("competition_name", "")),
            str(item.get("season_name", "")),
        ),
    )


def load_competition_matches(competition: dict) -> list[dict]:
    records = _get_json(
        f"{OPEN_DATA}/matches/{competition['competition_id']}/"
        f"{competition['season_id']}.json"
    )
    return sorted(
        records,
        key=lambda item: (str(item.get("match_date", "")), int(item.get("match_id", 0))),
        reverse=True,
    )


def _normalize_position(name: object) -> str | None:
    if not isinstance(name, str):
        return None
    value = name.casefold().replace("-", " ")
    if "goalkeeper" in value or value.strip() == "gk":
        return "GK"
    if "striker" in value or "center forward" in value or "centre forward" in value:
        return "ST"
    if "wing" in value or "forward" in value:
        return "LW" if "left" in value else ("RW" if "right" in value else "ST")
    if any(word in value for word in ("back", "defence", "defender")):
        if "center" in value or "centre" in value:
            return "CB"
        return "LB" if "left" in value else ("RB" if "right" in value else "CB")
    if "midfield" in value:
        return "LM" if "left" in value else ("RM" if "right" in value else "CM")
    if value.strip().upper() in POSITION_INDEX:
        return value.strip().upper()
    return None


def _infer_position(x: float, y: float) -> str:
    lane = "left" if y < 68 / 3 else ("right" if y >= 68 * 2 / 3 else "center")
    if x < 18:
        return "GK"
    if x < 38:
        return {"left": "LB", "center": "CB", "right": "RB"}[lane]
    if x < 72:
        return {"left": "LM", "center": "CM", "right": "RM"}[lane]
    return {"left": "LW", "center": "ST", "right": "RW"}[lane]


def _field_location(
    location: object,
    rotate: bool,
    statsbomb_coordinates: bool = False,
) -> tuple[float, float] | None:
    if not isinstance(location, (list, tuple)) or len(location) < 2:
        return None
    try:
        x, y = float(location[0]), float(location[1])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    if statsbomb_coordinates or x > 105 or y > 68:
        x, y = x * (105 / 120), y * (68 / 80)
    if rotate:
        x, y = 105 - x, 68 - y
    return min(105.0, max(0.0, x)), min(68.0, max(0.0, y))


def _iter_json_array(url: str):
    """Decode a large JSON event array one event at a time."""
    response = requests.get(url, headers=HEADERS, timeout=(10, 60), stream=True)
    response.raise_for_status()
    decoder = json.JSONDecoder()
    buffer = ""
    started = False
    try:
        for chunk in response.iter_content(chunk_size=64 * 1024, decode_unicode=True):
            if not chunk:
                continue
            if isinstance(chunk, bytes):
                chunk = chunk.decode("utf-8")
            buffer += chunk
            while True:
                buffer = buffer.lstrip()
                if not started:
                    if not buffer:
                        break
                    if buffer[0] != "[":
                        raise ValueError("Ожидался JSON-массив событий.")
                    buffer = buffer[1:]
                    started = True
                    continue
                buffer = buffer.lstrip()
                if not buffer:
                    break
                if buffer[0] == ",":
                    buffer = buffer[1:]
                    continue
                if buffer[0] == "]":
                    return
                try:
                    event, end = decoder.raw_decode(buffer)
                except json.JSONDecodeError:
                    break
                yield event
                buffer = buffer[end:]
        if buffer.strip() not in ("", "]"):
            raise ValueError("Получен неполный JSON-массив событий.")
    finally:
        response.close()


class Profile:
    """Bounded-size match accumulator; raw events are never retained."""

    def __init__(self) -> None:
        self.heat = np.zeros((len(POSITIONS), 6, 4), dtype=np.float64)
        self.metric_totals = defaultdict(float)
        self.position_events = np.zeros(len(POSITIONS), dtype=np.int64)
        self.matches = 0

    def add_event(
        self,
        x: float,
        y: float,
        position: str | None,
        event_name: str,
    ) -> None:
        position = position or _infer_position(x, y)
        index = POSITION_INDEX.get(position)
        if index is None:
            return
        x_bin = min(5, int(x / 105 * 6))
        y_bin = min(3, int(y / 68 * 4))
        self.heat[index, x_bin, y_bin] += 1
        self.position_events[index] += 1
        self.metric_totals["touches"] += 1
        self.metric_totals["x_sum"] += x
        if y < 68 / 3:
            self.metric_totals["left"] += 1
        elif y >= 68 * 2 / 3:
            self.metric_totals["right"] += 1
        else:
            self.metric_totals["center"] += 1
        event_name = str(event_name).casefold()
        if "shot" in event_name:
            self.metric_totals["shots"] += 1
        if "pass" in event_name:
            self.metric_totals["passes"] += 1

    def finish_match(self) -> None:
        self.matches += 1

    def as_dict(self, team: str) -> dict:
        matches = max(1, self.matches)
        touches = self.metric_totals["touches"]
        metrics = {
            "avg_x": self.metric_totals["x_sum"] / touches if touches else 0.0,
            "left_activity": self.metric_totals["left"] / touches if touches else 0.0,
            "center_activity": self.metric_totals["center"] / touches if touches else 0.0,
            "right_activity": self.metric_totals["right"] / touches if touches else 0.0,
            "shots_per_match": self.metric_totals["shots"] / matches,
            "touches_per_match": touches / matches,
        }
        return {
            "team": team,
            "heat": self.heat / matches,
            "position_events": self.position_events.copy(),
            "metrics": metrics,
            "passes_per_match": self.metric_totals["passes"] / matches,
            "matches": self.matches,
        }


def _profile_statsbomb_match(profile: Profile, match_id: int, team: str, teams: dict) -> None:
    team_id = next(
        (
            identifier
            for identifier, name in teams.items()
            if isinstance(identifier, int)
            and isinstance(name, str)
            and name.casefold() == team.casefold()
        ),
        None,
    )
    if team_id is None:
        raise ValueError(f"Команда «{team}» не найдена в выбранном матче.")
    for event in _iter_json_array(f"{OPEN_DATA}/events/{match_id}.json"):
        event_team = event.get("team") or {}
        if event_team.get("id") != team_id:
            continue
        location = event.get("location")
        if not location:
            continue
        period = int(event.get("period", 1) or 1)
        team_is_home = team_id == teams.get("home_id")
        # StatsBomb's home side attacks toward +x in odd periods.
        attacks_positive = (period % 2 == 1) == team_is_home
        coordinates = _field_location(
            location,
            rotate=not attacks_positive,
            statsbomb_coordinates=True,
        )
        if coordinates is None:
            continue
        x, y = coordinates
        position_info = event.get("position") or {}
        event_info = event.get("type") or {}
        profile.add_event(
            x,
            y,
            _normalize_position(position_info.get("name")),
            str(event_info.get("name", "")),
        )
    profile.finish_match()


def _profile_csv_match(profile: Profile, path: str, team: str) -> None:
    with open(path, "r", encoding="utf-8-sig", newline="") as file:
        sample = file.read(4096)
        file.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=";,\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(file, dialect=dialect)
        if not reader.fieldnames:
            raise ValueError(f"В CSV-файле «{Path(path).name}» нет заголовков.")
        fields = {name.casefold(): name for name in reader.fieldnames if name}
        x_field = fields.get("field_x") or fields.get("x")
        y_field = fields.get("field_y") or fields.get("y")
        if not x_field or not y_field:
            raise ValueError(
                f"В CSV-файле «{Path(path).name}» нужны колонки field_x/field_y или x/y."
            )
        team_field = fields.get("team")
        position_field = fields.get("position")
        event_field = fields.get("event") or fields.get("event_type")
        object_type_field = fields.get("object_type")
        rows = 0
        for row in reader:
            if object_type_field and (row.get(object_type_field) or "").casefold() != "player":
                continue
            if team_field and (row.get(team_field) or "").casefold() != team.casefold():
                continue
            location = _field_location(
                [row.get(x_field), row.get(y_field)],
                rotate=False,
            )
            if location is None:
                continue
            event_name = (row.get(event_field) or "") if event_field else ""
            profile.add_event(
                *location,
                _normalize_position(row.get(position_field)) if position_field else None,
                event_name,
            )
            rows += 1
        if rows == 0:
            raise ValueError(
                f"В файле «{Path(path).name}» нет событий команды «{team}» "
                "с корректными координатами."
            )
    profile.finish_match()


def _match_team_names(match: dict) -> tuple[str, str]:
    return (
        str((match.get("home_team") or {}).get("home_team_name", "")),
        str((match.get("away_team") or {}).get("away_team_name", "")),
    )


def _build_profile(team: str, matches: list[dict], csv_files: dict, progress) -> dict:
    profile = Profile()
    for index, match in enumerate(matches, 1):
        progress(f"«{team}»: матч {index}/{len(matches)}")
        local_path = csv_files.get(str(match.get("match_id")))
        if local_path:
            _profile_csv_match(profile, local_path, team)
            continue
        home, away = _match_team_names(match)
        team_ids = {
            "home_id": (match.get("home_team") or {}).get("home_team_id"),
            "away_id": (match.get("away_team") or {}).get("away_team_id"),
            (match.get("home_team") or {}).get("home_team_id"): home,
            (match.get("away_team") or {}).get("away_team_id"): away,
        }
        _profile_statsbomb_match(profile, int(match["match_id"]), team, team_ids)
    if profile.matches != len(matches):
        raise ValueError(f"Не удалось обработать все матчи команды «{team}».")
    return profile.as_dict(team)


def _similarity(left: dict, right: dict) -> tuple[float, list[dict]]:
    scores = []
    for index, position in enumerate(POSITIONS):
        a = left["heat"][index].reshape(-1)
        b = right["heat"][index].reshape(-1)
        sum_a, sum_b = float(a.sum()), float(b.sum())
        if sum_a == 0 and sum_b == 0:
            score = 1.0
        elif sum_a == 0 or sum_b == 0:
            score = 0.0
        else:
            score = 1 - 0.5 * float(np.abs(a / sum_a - b / sum_b).sum())
        scores.append({"position": position, "similarity": score})
    heat_score = sum(row["similarity"] for row in scores) / len(scores)

    metric_scores = []
    for metric in METRICS:
        a = float(left["metrics"][metric])
        b = float(right["metrics"][metric])
        if metric == "avg_x":
            distance = abs(a - b) / 105.0
        elif metric.endswith("_per_match"):
            distance = abs(a - b) / max(a, b, 1.0)
        else:
            distance = abs(a - b) / max(a, b, 1e-9)
        metric_scores.append(max(0.0, 1 - distance))
    metric_score = sum(metric_scores) / len(metric_scores)
    return 0.6 * heat_score + 0.4 * metric_score, scores


def _export_report(path: str, results: list[dict]) -> str:
    from openpyxl import Workbook

    csv_path = str(Path(path).with_suffix(".csv"))
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file, delimiter=";")
        writer.writerow(
            ["Место", "Команда", "Индекс, %"]
            + [f"{position}, %" for position in POSITIONS]
        )
        for place, result in enumerate(results, 1):
            writer.writerow(
                [place, result["team"], round(result["score"] * 100, 1)]
                + [round(row["similarity"] * 100, 1) for row in result["positions"]]
            )

    workbook = Workbook()
    ranking = workbook.active
    ranking.title = "Рейтинг"
    ranking.append(["Место", "Команда", "Индекс, %", "Сходство карт, %", "Сходство метрик, %"])
    details = workbook.create_sheet("Позиции")
    details.append(["Команда", "Позиция", "Сходство, %"])
    metrics_sheet = workbook.create_sheet("Метрики")
    metrics_sheet.append(["Команда", *METRICS, "Пасов за матч"])
    for place, result in enumerate(results, 1):
        ranking.append(
            [
                place,
                result["team"],
                round(result["score"] * 100, 1),
                round(result["heat_score"] * 100, 1),
                round(result["metric_score"] * 100, 1),
            ]
        )
        for row in result["positions"]:
            details.append(
                [result["team"], row["position"], round(row["similarity"] * 100, 1)]
            )
        metrics_sheet.append(
            [
                result["team"],
                *[round(result["profile"]["metrics"][metric], 2) for metric in METRICS],
                round(result["profile"]["passes_per_match"], 2),
            ]
        )
    workbook.save(path)
    return csv_path


class AnalyzerApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Football Tactics Analyzer")
        self.root.geometry("1180x820")
        self.root.minsize(940, 680)
        self.root.configure(bg="#19222c")
        self.messages: queue.Queue = queue.Queue()
        self.competitions: list[dict] = []
        self.matches: list[dict] = []
        self.match_by_label: dict[str, dict] = {}
        self.local_files: dict[tuple[str, int, int], str] = {}
        self.match_vars: dict[tuple[str, int, int], tk.StringVar] = {}
        self.match_boxes: dict[tuple[str, int, int], ttk.Combobox] = {}
        self.team_boxes: dict[str, ttk.Combobox] = {}
        self.results: list[dict] = []
        self._style()
        self._build_ui()
        self.root.after(100, self._poll_messages)
        threading.Thread(target=self._load_competitions, daemon=True).start()

    def _style(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#19222c")
        style.configure("TLabel", background="#19222c", foreground="#e9f0f7")
        style.configure("TNotebook", background="#19222c", borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            background="#263746",
            foreground="#e9f0f7",
            padding=(16, 9),
        )
        style.map("TNotebook.Tab", background=[("selected", "#137c8b")])
        style.configure(
            "Treeview",
            background="#24313e",
            fieldbackground="#24313e",
            foreground="#e9f0f7",
            rowheight=27,
        )
        style.configure("Treeview.Heading", background="#137c8b", foreground="white")
        style.configure("TButton", padding=(10, 6))

    def _build_ui(self) -> None:
        header = ttk.Frame(self.root, padding=(18, 12))
        header.pack(fill="x")
        ttk.Label(
            header,
            text="АНАЛИЗ ТАКТИЧЕСКОГО ПРОФИЛЯ",
            font=("Segoe UI", 18, "bold"),
        ).pack(side="left")
        self.status = tk.StringVar(value="Загрузка списка соревнований…")
        ttk.Label(header, textvariable=self.status).pack(side="right")

        selectors = ttk.Frame(self.root, padding=(18, 0, 18, 10))
        selectors.pack(fill="x")
        ttk.Label(selectors, text="Соревнование / сезон:").pack(side="left")
        self.competition_var = tk.StringVar()
        self.competition_box = ttk.Combobox(
            selectors, textvariable=self.competition_var, state="readonly", width=62
        )
        self.competition_box.pack(side="left", padx=8)
        self.competition_box.bind("<<ComboboxSelected>>", self._competition_changed)

        self.tabs = ttk.Notebook(self.root)
        self.tabs.pack(fill="both", expand=True, padx=18, pady=(0, 14))
        self.main_tab = ttk.Frame(self.tabs, padding=16)
        self.candidates_tab = ttk.Frame(self.tabs, padding=16)
        self.results_tab = ttk.Frame(self.tabs, padding=14)
        self.tabs.add(self.main_tab, text="1 · Основная команда")
        self.tabs.add(self.candidates_tab, text="2 · Кандидаты")
        self.tabs.add(self.results_tab, text="3 · Рейтинг и карты")
        self._build_main_tab()
        self._build_candidates_tab()
        self._build_results_tab()

    def _team_controls(self, parent, key: str, label: str, width: int = 38) -> None:
        ttk.Label(parent, text=label, font=("Segoe UI", 11, "bold")).pack(anchor="w", pady=(5, 4))
        box = ttk.Combobox(parent, state="normal", width=width)
        box.pack(anchor="w", fill="x")
        self.team_boxes[key] = box
        box.bind("<<ComboboxSelected>>", lambda _event, team_key=key: self._team_changed(team_key))

    def _match_row(self, parent, key: tuple[str, int, int], number: int) -> None:
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=4)
        ttk.Label(row, text=f"Матч {number}", width=10).pack(side="left")
        variable = tk.StringVar()
        box = ttk.Combobox(row, textvariable=variable, state="readonly")
        box.pack(side="left", fill="x", expand=True, padx=(0, 8))
        box.bind(
            "<<ComboboxSelected>>",
            lambda _event, slot=key: self.local_files.pop(slot, None),
        )
        ttk.Button(row, text="Импорт CSV…", command=lambda slot=key: self._import_csv(slot)).pack(
            side="right"
        )
        self.match_vars[key] = variable
        self.match_boxes[key] = box

    def _build_main_tab(self) -> None:
        ttk.Label(
            self.main_tab,
            text="Выберите команду и три наиболее свежих матча. При необходимости любой матч "
            "можно заменить локальным CSV.",
            wraplength=950,
        ).pack(anchor="w", pady=(0, 14))
        self._team_controls(self.main_tab, "main", "Основная команда")
        self.main_matches = ttk.LabelFrame(self.main_tab, text="Матчи для эталонного профиля", padding=10)
        self.main_matches.pack(fill="x", pady=12)
        for index in range(3):
            self._match_row(self.main_matches, ("main", 0, index), index + 1)
        ttk.Label(
            self.main_tab,
            text="Профиль усредняется по трём матчам: тепловые карты 6×4 для каждой позиции "
            "и статистика активности.",
            wraplength=950,
        ).pack(anchor="w", pady=(5, 0))

    def _build_candidates_tab(self) -> None:
        ttk.Label(
            self.candidates_tab,
            text="Укажите пять команд-кандидатов. Для каждой автоматически выбраны три "
            "последних матча соревнования; их можно поменять или импортировать CSV.",
            wraplength=950,
        ).pack(anchor="w", pady=(0, 12))
        scroll_area = ttk.Frame(self.candidates_tab)
        scroll_area.pack(fill="both", expand=True)
        canvas = tk.Canvas(
            scroll_area,
            background="#19222c",
            highlightthickness=0,
        )
        scrollbar = ttk.Scrollbar(scroll_area, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        list_frame = ttk.Frame(canvas)
        window = canvas.create_window((0, 0), window=list_frame, anchor="nw")
        list_frame.bind(
            "<Configure>",
            lambda _event: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda event: canvas.itemconfigure(window, width=event.width),
        )
        canvas.bind(
            "<MouseWheel>",
            lambda event: canvas.yview_scroll(int(-event.delta / 120), "units"),
        )
        self.candidate_rows = []
        for index in range(5):
            group = ttk.LabelFrame(
                list_frame,
                text=f"Кандидат {index + 1}",
                padding=(10, 7),
            )
            group.pack(fill="x", pady=4)
            team_key = f"candidate_{index}"
            self._team_controls(group, team_key, "Команда")
            match_group = ttk.Frame(group)
            match_group.pack(fill="x", pady=(3, 0))
            for match_index in range(3):
                self._match_row(
                    match_group,
                    ("candidate", index, match_index),
                    match_index + 1,
                )
            self.candidate_rows.append(group)

    def _build_results_tab(self) -> None:
        toolbar = ttk.Frame(self.results_tab)
        toolbar.pack(fill="x", pady=(0, 10))
        self.calculate_button = ttk.Button(
            toolbar,
            text="РАССЧИТАТЬ ТОП-3",
            command=self._calculate,
        )
        self.calculate_button.pack(side="left")
        self.export_button = ttk.Button(
            toolbar,
            text="Экспорт отчёта Excel + CSV",
            command=self._export,
            state="disabled",
        )
        self.export_button.pack(side="left", padx=8)

        self.ranking = ttk.Treeview(
            self.results_tab,
            columns=("place", "team", "score", "heat", "stats"),
            show="headings",
            height=4,
        )
        for column, title, width in (
            ("place", "Место", 70),
            ("team", "Команда", 260),
            ("score", "Общий индекс", 130),
            ("heat", "Тепловые карты", 140),
            ("stats", "Статистика", 130),
        ):
            self.ranking.heading(column, text=title)
            self.ranking.column(column, width=width, anchor="center")
        self.ranking.pack(fill="x", pady=(0, 8))
        self.detail_label = ttk.Label(
            self.results_tab,
            text="После расчёта выберите строку рейтинга, чтобы увидеть сравнение позиций.",
        )
        self.detail_label.pack(anchor="w", pady=(4, 8))
        self.ranking.bind("<<TreeviewSelect>>", self._show_selected_result)
        self.chart_frame = ttk.Frame(self.results_tab)
        self.chart_frame.pack(fill="both", expand=True)
        self.chart_canvas = None

    def _load_competitions(self) -> None:
        try:
            competitions = load_competitions()
            self.messages.put(("competitions", competitions))
        except Exception as error:
            self.messages.put(("error", f"Не удалось загрузить список соревнований: {error}"))

    def _poll_messages(self) -> None:
        try:
            while True:
                kind, payload = self.messages.get_nowait()
                if kind == "competitions":
                    self._set_competitions(payload)
                elif kind == "matches":
                    self._set_matches(payload)
                elif kind == "progress":
                    self.status.set(payload)
                elif kind == "results":
                    self._set_results(payload)
                elif kind == "error":
                    self.status.set("Ошибка")
                    self.calculate_button.configure(state="normal")
                    messagebox.showerror("Football Tactics Analyzer", payload, parent=self.root)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_messages)

    def _set_competitions(self, competitions: list[dict]) -> None:
        self.competitions = competitions
        self.competition_labels = [
            f"{item.get('competition_name', 'Соревнование')} — "
            f"{item.get('season_name', 'сезон')} "
            f"(ID {item.get('competition_id')}/{item.get('season_id')})"
            for item in competitions
        ]
        self.competition_box["values"] = self.competition_labels
        if competitions:
            self.competition_box.current(0)
            self.status.set(f"Доступно соревнований: {len(competitions)}")
            self._competition_changed()
        else:
            self.status.set("Список соревнований пуст")

    def _competition_changed(self, _event=None) -> None:
        index = self.competition_box.current()
        if index < 0:
            return
        competition = self.competitions[index]
        self.status.set("Загрузка матчей соревнования…")
        threading.Thread(
            target=self._load_matches_worker,
            args=(competition,),
            daemon=True,
        ).start()

    def _load_matches_worker(self, competition: dict) -> None:
        try:
            matches = load_competition_matches(competition)
            self.messages.put(("matches", matches))
        except Exception as error:
            self.messages.put(("error", f"Не удалось загрузить матчи: {error}"))

    def _set_matches(self, matches: list[dict]) -> None:
        self.matches = matches
        self.match_by_label.clear()
        labels = []
        team_names = set()
        for match in matches:
            home, away = _match_team_names(match)
            team_names.update(name for name in (home, away) if name)
            label = (
                f"{match.get('match_date', 'Дата неизвестна')} · {home} — {away} "
                f"(#{match.get('match_id')})"
            )
            self.match_by_label[label] = match
            labels.append(label)
        teams = sorted(team_names)
        self.team_boxes["main"]["values"] = teams
        for key, box in self.team_boxes.items():
            if key == "main":
                continue
            box["values"] = teams
        if teams:
            self.team_boxes["main"].set(teams[0])
            self._team_changed("main")
            candidates = [name for name in teams if name.casefold() != teams[0].casefold()]
            if not candidates:
                candidates = teams
            for index in range(5):
                candidate = candidates[index % len(candidates)]
                self.team_boxes[f"candidate_{index}"].set(candidate)
                self._team_changed(f"candidate_{index}")
        for box in self.match_boxes.values():
            box["values"] = labels
        self.status.set(f"Загружено матчей: {len(matches)} · команд: {len(teams)}")

    def _team_changed(self, team_key: str) -> None:
        team = self.team_boxes[team_key].get().casefold()
        team_matches = []
        for match in self.matches:
            if team in (name.casefold() for name in _match_team_names(match)):
                team_matches.append(match)
        for match_index in range(3):
            slot = ("main", 0, match_index) if team_key == "main" else (
                "candidate",
                int(team_key.rsplit("_", 1)[1]),
                match_index,
            )
            box = self.match_boxes[slot]
            if match_index < len(team_matches):
                match = team_matches[match_index]
                label = next(
                    (name for name, value in self.match_by_label.items() if value is match),
                    "",
                )
                box.set(label)
            else:
                box.set("")
            self.local_files.pop(slot, None)

    def _import_csv(self, slot: tuple[str, int, int]) -> None:
        path = filedialog.askopenfilename(
            parent=self.root,
            title="Выберите CSV после видеоанализа",
            filetypes=(("CSV-файлы", "*.csv"), ("Все файлы", "*.*")),
        )
        if not path:
            return
        self.local_files[slot] = path
        self.match_vars[slot].set(f"Локальный CSV · {Path(path).name}")
        team_key = "main" if slot[0] == "main" else f"candidate_{slot[1]}"
        if not self.team_boxes[team_key].get().strip():
            self.team_boxes[team_key].set(Path(path).stem)

    def _selected_matches(self, side: str, candidate_index: int = 0) -> tuple[str, list[dict], dict]:
        team_key = "main" if side == "main" else f"candidate_{candidate_index}"
        team = self.team_boxes[team_key].get().strip()
        if not team:
            raise ValueError(f"Укажите название команды {team_key}.")
        matches = []
        local = {}
        for match_index in range(3):
            slot = (side, candidate_index, match_index)
            csv_file = self.local_files.get(slot)
            if csv_file:
                match = {
                    "match_id": f"local-{side}-{candidate_index}-{match_index}",
                    "match_date": "",
                }
                local[str(match["match_id"])] = csv_file
                matches.append(match)
                continue
            label = self.match_vars[slot].get()
            match = self.match_by_label.get(label)
            if match is None:
                raise ValueError(
                    f"Для команды «{team}» выберите три матча или импортируйте CSV "
                    f"(не заполнен матч {match_index + 1})."
                )
            matches.append(match)
        return team, matches, local

    def _calculate(self) -> None:
        try:
            base_team, base_matches, base_files = self._selected_matches("main")
            candidates = [
                self._selected_matches("candidate", index)
                for index in range(5)
            ]
        except ValueError as error:
            messagebox.showwarning("Проверьте выбор", str(error), parent=self.root)
            return
        self.calculate_button.configure(state="disabled")
        self.export_button.configure(state="disabled")
        self.status.set("Расчёт профилей…")
        self.tabs.select(self.results_tab)
        threading.Thread(
            target=self._calculate_worker,
            args=(base_team, base_matches, base_files, candidates),
            daemon=True,
        ).start()

    def _calculate_worker(self, base_team, base_matches, base_files, candidates) -> None:
        try:
            base = _build_profile(
                base_team,
                base_matches,
                base_files,
                lambda text: self.messages.put(("progress", text)),
            )
            results = []
            for team, matches, local_files in candidates:
                candidate = _build_profile(
                    team,
                    matches,
                    local_files,
                    lambda text: self.messages.put(("progress", text)),
                )
                score, position_scores = _similarity(base, candidate)
                results.append(
                    {
                        "team": team,
                        "score": score,
                        "positions": position_scores,
                        "profile": candidate,
                        "base_heat": base["heat"],
                    }
                )
                del candidate
            results.sort(key=lambda result: result["score"], reverse=True)
            for result in results:
                result["heat_score"] = sum(
                    row["similarity"] for row in result["positions"]
                ) / len(POSITIONS)
                a, b = base["metrics"], result["profile"]["metrics"]
                distances = []
                for metric in METRICS:
                    if metric == "avg_x":
                        distance = abs(a[metric] - b[metric]) / 105.0
                    elif metric.endswith("_per_match"):
                        distance = abs(a[metric] - b[metric]) / max(
                            a[metric], b[metric], 1.0
                        )
                    else:
                        distance = abs(a[metric] - b[metric]) / max(
                            a[metric], b[metric], 1e-9
                        )
                    distances.append(max(0.0, 1 - distance))
                result["metric_score"] = sum(distances) / len(distances)
            del base
            self.messages.put(("results", results[:3]))
        except Exception as error:
            self.messages.put(("error", f"Ошибка расчёта: {error}"))

    def _set_results(self, results: list[dict]) -> None:
        self.results = results
        self.ranking.delete(*self.ranking.get_children())
        for index, result in enumerate(results, 1):
            self.ranking.insert(
                "",
                "end",
                iid=str(index - 1),
                values=(
                    index,
                    result["team"],
                    f"{result['score'] * 100:.1f}%",
                    f"{result['heat_score'] * 100:.1f}%",
                    f"{result['metric_score'] * 100:.1f}%",
                ),
            )
        self.calculate_button.configure(state="normal")
        self.export_button.configure(state="normal" if results else "disabled")
        self.status.set(f"Готово · результатов: {len(results)}")
        if results:
            first = self.ranking.get_children()[0]
            self.ranking.selection_set(first)
            self._show_selected_result()

    def _show_selected_result(self, _event=None) -> None:
        selected = self.ranking.selection()
        if not selected or not self.results:
            return
        result = self.results[int(selected[0])]
        profile = result["profile"]
        self.detail_label.configure(
            text=(
                f"{result['team']} · общий индекс {result['score'] * 100:.1f}% · "
                f"пасы {profile['passes_per_match']:.1f}/матч · "
                f"удары {profile['metrics']['shots_per_match']:.1f}/матч · "
                f"касания {profile['metrics']['touches_per_match']:.0f}/матч"
            )
        )
        for child in self.chart_frame.winfo_children():
            child.destroy()
        if self.chart_canvas:
            self.chart_canvas.figure.clear()
            self.chart_canvas.get_tk_widget().destroy()
            self.chart_canvas = None
        fig = Figure(figsize=(12, 4.7), facecolor="#19222c")
        axes = fig.subplots(2, 5).flatten()
        for index, (axis, position) in enumerate(zip(axes, POSITIONS)):
            base_map = result["base_heat"]
            a = base_map[index]
            b = profile["heat"][index]
            a = a / a.max() if a.max() else a
            b = b / b.max() if b.max() else b
            rgb = np.zeros((4, 6, 3), dtype=np.float32)
            rgb[:, :, 0] = a.T
            rgb[:, :, 2] = b.T
            axis.imshow(rgb, origin="lower", extent=(0, 105, 0, 68), aspect="auto")
            line_color = "#e9f0f7"
            axis.add_patch(
                Rectangle((0, 0), 105, 68, fill=False, edgecolor=line_color, linewidth=0.5)
            )
            axis.plot([52.5, 52.5], [0, 68], color=line_color, linewidth=0.45)
            axis.add_patch(
                Rectangle((0, 13.84), 16.5, 40.32, fill=False, edgecolor=line_color, linewidth=0.4)
            )
            axis.add_patch(
                Rectangle((88.5, 13.84), 16.5, 40.32, fill=False, edgecolor=line_color, linewidth=0.4)
            )
            axis.add_patch(
                Circle((52.5, 34), 9.15, fill=False, edgecolor=line_color, linewidth=0.4)
            )
            axis.set_xlim(0, 105)
            axis.set_ylim(0, 68)
            axis.set_xticks([])
            axis.set_yticks([])
            score = result["positions"][index]["similarity"] * 100
            axis.set_title(f"{position} · {score:.0f}%", color="white", fontsize=9)
            axis.set_facecolor("#23313d")
        fig.suptitle("Наложение: эталон — красный · кандидат — синий", color="white", fontsize=11)
        fig.tight_layout(rect=(0, 0, 1, 0.94))
        self.chart_canvas = FigureCanvasTkAgg(fig, master=self.chart_frame)
        self.chart_canvas.draw()
        self.chart_canvas.get_tk_widget().pack(fill="both", expand=True)
        plt.close("all")

    def _export(self) -> None:
        if not self.results:
            return
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="Экспорт отчёта",
            defaultextension=".xlsx",
            initialfile="football_tactics_report.xlsx",
            filetypes=(("Excel", "*.xlsx"),),
        )
        if not path:
            return
        try:
            csv_path = _export_report(path, self.results)
            messagebox.showinfo(
                "Экспорт завершён",
                f"Excel: {path}\nCSV: {csv_path}",
                parent=self.root,
            )
        except Exception as error:
            messagebox.showerror("Ошибка экспорта", str(error), parent=self.root)


def main() -> None:
    root = tk.Tk()
    AnalyzerApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
