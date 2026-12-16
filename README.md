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

## Windows-приложение

Запустите `python app_windows.py` (нужны Python 3.11+, `numpy`, `matplotlib` и
`openpyxl`) или скачайте `FootballTacticsAnalyzer.exe` из артефактов GitHub
Actions. Приложение загружает список соревнований, сезонов и матчей StatsBomb
Open Data; выберите три матча основной команды и по три матча для пяти разных
команд-кандидатов. Расчет обрабатывает события по одному матчу, строит
позиционные матрицы 6 × 4 и сравнивает тепловые карты (60%) и статистику (40%).
Для импорта локальных файлов CSV используйте заголовки `team`, `position`,
`field_x`, `field_y` (координаты в метрах на поле 105 × 68; разделитель — запятая,
точка с запятой или табуляция). Столбец `event` необязателен; для подсчета пасов
и ударов в нем должны встречаться слова `pass` и `shot`.

Workflow `.github/workflows/build.yml` собирает Windows EXE на pull request,
push в `main`, запуск вручную и публикацию тега `v*`. Для тегов сборка также
прикрепляется к GitHub Release.

Парсер не использует FBref или Understat.

## Сравнение

`comparator.py` сравнивает два сформированных файла `match_tracking.csv`.
Например, запустите `compare_teams("match1_tracking.csv", "Team_A",
"match2_tracking.csv", "Team_B")` из Python.
