# football-tactics-analyzer

Загрузка открытых координат игроков и событий ударов без скачивания видео.

## API-парсер

`api_parser.py` запрашивает публичные JSON-данные Sofascore, а для поиска
матча при недоступности Sofascore пробует FotMob. Укажите ссылку на матч
Sofascore или команды и дату:

```bash
python api_parser.py "https://www.sofascore.com/football/match/.../12345678"
python api_parser.py "Команда 1 - Команда 2 16.12.2026"
```

Также доступен вызов из Python:

```python
from api_parser import fetch_match_data, load_statsbomb_match

result = fetch_match_data("Команда 1 - Команда 2 16.12.2026")
events = load_statsbomb_match(12345)
```

Для записи Excel-файла установите `openpyxl` (`python -m pip install openpyxl`).
При наличии `requests` он используется для HTTP-запросов; иначе применяется
стандартный `urllib`. `fetch_match_data` создаёт в текущей папке:

* `match_tracking.csv` с разделителем `;` и колонками `time_sec;frame;object_type;team;track_id;position;field_x;field_y;event;player_name;shirt_number`;
* `positions_summary.xlsx` с усреднёнными позициями игроков.

Команды обозначены `Team_A` (хозяева) и `Team_B` (гости). Координаты
пересчитываются в метры на поле 105 × 68. Если источник не сообщает позицию
игрока, она оценивается по координатам; итоговые коды: `GK`, `LB`, `CB`, `RB`,
`LM`, `CM`, `RM`, `LW`, `RW`, `ST`.

Sofascore heatmap-точки не содержат временных меток: для них в CSV
`time_sec` равен `0`, а `frame` — порядковый номер строки. Это пространственные
данные для сравнения тепловых карт, а не покадровый трекинг. Если отдельная
heatmap недоступна, используется средняя позиция игрока, когда она есть.
FotMob выступает резервом для поиска матча и доступных событий ударов; он не
гарантирует данные средних позиций или heatmap. Публичные API могут ограничить
запросы или не содержать выбранный матч/турнир, поэтому покрытие всех лиг и
матчей не гарантируется. При отказе API парсер сообщает ошибку, а не обходит
ограничение доступа.

`load_statsbomb_match(match_id)` загружает открытый JSON событий StatsBomb из
официального репозитория Open Data. Эта функция возвращает исходные события и
сама не экспортирует их в формат трекинга.

Парсер не использует FBref или Understat.

## Сравнение

`comparator.py` сравнивает два сформированных файла `match_tracking.csv`.
Например, запустите `compare_teams("match1_tracking.csv", "Team_A",
"match2_tracking.csv", "Team_B")` из Python.

## Windows-приложение

`app_windows.py` предоставляет графический интерфейс для выбора соревнования,
команды и трёх последних матчей из StatsBomb Open Data. Для сравнения задаются
пять команд-кандидатов; приложение ранжирует их по сходству тепловых карт
позиции (60%) и статистики (40%), показывает наложения на поле и экспортирует
отчёт в Excel и CSV.

Запуск из исходников (Python 3.11 или новее):

```bash
python -m pip install numpy matplotlib requests openpyxl
python app_windows.py
```

Для локальных файлов импортируйте CSV в каждом слоте матча. Поддерживаются
разделители `;`, `,` и табуляция, обязательны колонки `field_x`/`field_y` или
`x`/`y`; при наличии используются `team`, `position`, `event` и `object_type`.
Координаты CSV могут быть в масштабе 105 × 68 м или StatsBomb 120 × 80.
Если колонка `team` отсутствует, все строки файла относятся к выбранной команде.

Workflow `.github/workflows/build.yml` собирает
`FootballTacticsAnalyzer.exe` на Windows и прикрепляет его к каждому запуску
как артефакт. При публикации тега `v*` файл также добавляется в GitHub Release.
