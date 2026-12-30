# Географические мозаики: несколько съёмок, один доставленный продукт

`space_env.tasks.geodata_mosaic` добавляет географический workflow поверх
существующего native multi-input lifecycle. Вместо одной точки на область
агент получает несколько acquisition obligations и общий processing job.
Доставка оценивается по покрытию **исходной области**, а не по количеству
нажатых команд, числу участков или сумме площадей перекрывающихся снимков.

## Контракт исполнения

1. Локальный GeoJSON и `GeoSource` проходят существующий строгий importer.
2. Каждый выбранный Polygon/MultiPolygon part становится родительской AOI.
3. В её LAEA проекции строится регулярная сетка заданного размера в метрах,
   привязанная к минимуму bounds. Ячейки пересекаются с исходным polygon;
   holes, disconnected pieces и антимеридиан обрабатывает native geometry.
4. Для каждой непустой части выбирается interior representative point и
   создаются native target, acquisition request и отдельный raw product.
5. Один native transformation job требует **все** raw inputs родительской
   AOI и создаёт общий final product. В него наследуется native union
   coverage, quality/observation evidence и ancestry всех входов.
6. Все child requests ссылаются на этот final product и сохраняют один
   parent AOI и исходный `min_fraction`. Native delivery/coverage checks
   определяют выполнение; без ACK или с недостаточным покрытием успеха нет.

Это metadata-surrogate processing, **не stitching реальных изображений**.
Grid cell задаёт кандидатную точку наведения; её геометрия не подставляется
вместо camera footprint. Реальные footprints создаются только native
исполнением, могут перекрывать несколько ячеек, не покрыть нужный участок
или вообще не материализоваться. Разбиение не доказывает выполнимость.

В v1 одна камера на компиляцию: raw inputs должны оставаться у одного
исполнителя для локальной обработки. Общий workspace и все входы должны
поместиться в настоящие memory reservations модели. Размеры, время и
мощность обработки объявляет caller; автоматической оценки стоимости
алгоритма обработки изображений здесь нет. Варианты final-product relay
через существующие gateways сохраняются. Raw migration и распределённый
merge между камерами этим конструктором не реализованы и не имитируются.

## Параметры и запуск

`GeoMosaicSpec` содержит обычный `GeoMissionSpec` в поле `mission`,
`tile_edge_m` от 100 до 100000 м и `max_tiles` от 1 до 64 суммарно.
Дополнительно действуют mission.max_requests, native catalogue budget
и предварительный предел 4096 candidate grid cells на одну область.
Превышение бюджета отклоняет компиляцию целиком; скрытого усечения нет.
Очень маленький tile edge не означает высокую разрешающую способность камеры.

```json
{
  "mission": {
    "cameras": ["a"],
    "destination": "Ground",
    "deadline_sec": 20.0,
    "min_fraction": 0.95,
    "max_requests": 16,
    "max_calls": 128
  },
  "tile_edge_m": 20000.0,
  "max_tiles": 16
}
```

```bash
python -m space_env.tasks.geodata_mosaic \
  --geojson areas.geojson --source source.json --scene scene.json \
  --spec mosaic.json --output artifacts/my-mosaic-case.json
```

Входы ограничены 16 MiB каждый; существующий output не перезаписывается.
Case имеет schema `space-env.geodata-mosaic/1` и содержит исходные входы,
parent/tile mapping, group IDs, конфигурацию native DAG и data_sources.
`verify_geo_mosaic` заново компилирует весь case: пересчитанный seal после
перемещения tile target не обходит проверку. Орбиты, камеры, bus, радиотракт
и позиции станций не изменяются ради успеха. Существующие заявки/продукты
не стираются: требуется такая же empty-demand scene, как для GeoMission.

В Python:

```python
from space_env.tasks.geodata_mosaic import compile_geo_mosaic
from space_env.tasks.geodata_mission import run_geo_mission
from space_env.industrial.workbench import save_mission

case = compile_geo_mosaic(geojson, source, scene, specification)
record = run_geo_mission(case)
save_mission(record, "artifacts/my-mosaic")
```

API `/api/mission-workflows/geographic` принимает такой case либо четыре
inputs с вложенной mosaic specification. Общие HTTP budget 2 MiB,
creation-key/revision/provenance contracts и terminal-only training export
остаются прежними. В UI достаточно загрузить compiled case или inputs JSON.

## Наблюдения, остаток и учёт результата

Публичное [coverage](PUBLIC_COVERAGE.md) по-прежнему содержит per-request
evidence. Дополнительно `coverage.groups` агрегирует видимые requests,
разделяющие один AOI и final product, когда их как минимум два. Это union
в одной родительской проекции с deduplicated raw-source samples.
Невыпущенные requests не раскрывают group ID, target или плановый контур.
Группа из одного участка использует обычный per-request coverage view.

`acquired.remaining_geometry_m` и `remaining_area_m2` дают дополнение
известного footprint union до parent polygon, включая holes. Пустая
история съёмки оставляет всю AOI. Это геометрический остаток по полученным
данным, не прогноз будущей доступности и не quality-aware residual.

Карта показывает parent AOI, выбранный участок жёлтым пунктиром, target,
общие acquired/delivered слои и опциональный непокрытый остаток.
Для многосъёмочных групп счётчик показывает мозаики, а report также хранит
`completed_mosaics`; число child acquisition requests остаётся отдельным.
SFT/RL получают причинные group/residual observations, source notices
и native reward. Неуспех сохраняется только как RL, не положительный SFT.

Все входы DAG обязательны. Достижение покрытия ранними кадрами не удаляет
остальные обязательства и не меняет граф. Baseline выбирает допустимые
текущие команды существующим bounded allocation planner. Автоматическое
создание новых gap targets, отмена избыточных tile obligations и перенос
незавершённого workspace остаются следующими задачами.

Отдельный [adaptive controller](GEOGRAPHIC_ADAPTIVE.md) теперь умеет
создавать online requests/jobs по текущему остатку, выбирая из фиксированного
candidate bank. Он сохраняет уже созданные продукты, но не переписывает
этот fixed multi-input DAG и не генерирует произвольные новые координаты.

## Проверка и область применимости

`examples.modeling.geographic_mosaic_study` сравнивает single-point и
четырёхсъёмочную мозаику на одной явно синтетической AOI около 30×30 км,
с теми же орбитами, оборудованием и горизонтом. Требование 95% не ослабляется.
Размер сетки — 20 км, quality grid — объявленные 5 км. Это не реальные
OSM данные, не flight calibration и не benchmark превосходства.

```bash
python -m examples.modeling.geographic_mosaic_study --output artifacts/my-mosaics
python -m examples.modeling.geographic_workbench_ui --mosaic \
  --base-url http://127.0.0.1:8897 --output artifacts/my-mosaic-ui
```

Browser smoke требует Playwright/Chromium; можно передать
`--browser-executable /path/to/chrome`. Он проверяет выбранную ячейку,
остаток после первого capture, ACK, счётчик мозаик, JSON float seals,
downloaded episode replay и точное совпадение training rows. Это локальный
ручной запуск; CI не добавлен.

## Результат локальной приёмки

149 тестов прошли: 12 новых mosaic tests и 137 regression.
В паре с идентичными исходными AOI, assets и mission parameters одна
съёмка дала около 54,484% приобретённого/доставленного покрытия и native
`coverage_requirement`; мозаика из четырёх кадров дала практически 100%
и ACK на t=12 с. Порог в обоих случаях — 95%, call budget не исчерпан.
Подготовлены два replay-verified RL episodes и один eligible SFT episode.

Browser выполнил полный workflow, проверил residual/tile overlays,
счётчик одной мозаики и independent replay downloaded episode/rows.
Отдельно проверены понятные номера участков в action labels.
Installed wheel исполнил и проверил четырёхкадровый DAG; 411 Python sources
и четыре UI assets совпали с checkout. Геометрия/ресурсы остаются
синтетическими: этот результат не подтверждает калибровку реальной камеры.
Результаты и хеши: [GEOGRAPHIC_MOSAICS_V1](acceptance/GEOGRAPHIC_MOSAICS_V1.json).
