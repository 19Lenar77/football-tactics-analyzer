# football-tactics-analyzer

Загрузка открытых координат игроков и событий ударов без скачивания видео.

## Самообучение и данные матчей

`football_self_learning.py` получает данные через `api_fetcher.py` в таком
порядке: локальный кэш, Sofascore через RapidAPI, открытый ESPN и API
Football186 через RapidAPI. ESPN покрывает высшие лиги Англии, Испании, Италии,
Германии и Франции, Кубок Испании и еврокубки. Матч сохраняется только при
наличии статистики или реального стартового состава.

Ключи RapidAPI задаются локально в `api_keys.json`:

```json
{"rapidapi_keys": ["YOUR_RAPIDAPI_KEY"]}
```

Этот файл и каталог кэша матчей не следует добавлять в Git. Без ключей доступны
локальный кэш и открытый ESPN.

## Windows-приложение

Запустите `python app_windows.py` (нужны Python 3.11+, `numpy`, `pandas`,
`requests`, `certifi`, `matplotlib` и `openpyxl`). Приложение не запрашивает
данные Sofascore: распознайте три ссылки Flashscore для основной команды и хотя
бы одного кандидата, экспортируйте `task_for_colab.json`, обработайте задание в
Google Colab и загрузите ZIP с `manifest.json` (необязательно) и файлами
`main_1.csv`, `cand_1_2.csv` и т. п. CSV должен быть с разделителем `;` и
содержать `position`, `field_x`, `field_y`; `event` необязателен, значение
`shot` учитывается в статистике. Приложение строит позиционные матрицы 6 × 4 и
сравнивает тепловые карты (60%) и статистику (40%), после чего позволяет
экспортировать отчет Excel/CSV и изображение наложения тепловых карт.

Workflow `.github/workflows/build.yml` собирает Windows EXE на pull request,
push в `main`, запуск вручную и публикацию тега `v*`. Для тегов сборка также
прикрепляется к GitHub Release.

Парсер не использует FBref или Understat.

## Сравнение

`comparator.py` сравнивает два сформированных файла `match_tracking.csv`.
Например, запустите `compare_teams("match1_tracking.csv", "Team_A",
"match2_tracking.csv", "Team_B")` из Python.
