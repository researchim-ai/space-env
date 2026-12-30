# География → исполняемые миссии и обучающие эпизоды

`space_env.tasks.geodata_mission` связывает локальный GeoJSON с native
EO → processing → delivery workflow. Это продолжение [offline importer](OPEN_GEODATA.md),
а не генератор орбит, снимков или скрыто выполнимых примеров.

## Входы и результат

Конструктору нужны четыре JSON-объекта:

1. RFC7946 FeatureCollection с Polygon/MultiPolygon и стабильными feature IDs.
2. `GeoSource`: источник, UTC snapshot, лицензия, ссылка и атрибуция.
3. Пользовательская native spacecraft/dynamic scene с оборудованием,
   орбитами, станциями и пустыми requests/jobs/products.
4. `GeoMissionSpec`: допустимые камеры, необязательные шлюзы, наземная станция,
   release/deadline, покрытие, длительности, размеры продуктов и стоимость CPU.

Фильтр `tag_filter` объединяет ключи через AND, значения одного ключа через OR.
Каждая выбранная часть Polygon/MultiPolygon становится отдельной заявкой.
Пропущенные фильтром части учитываются в `selection`, превышение бюджета
отклоняет компиляцию целиком. Глобальный запрос на объединение всех частей
или автоматическая нарезка огромной области здесь не реализованы.

В локальной равновеликой проекции выбирается `representative_point()`
внутри полигона с учётом holes. Он задаёт acquisition target; требование
покрытия относится ко **всей области**, а не к этому месту. Орбиты, bus,
камеры, радиотракт и позиции станций конструктор не меняет. Точка, доступная
для наведения, не гарантирует покрытие области или доставку до deadline.

Для каждой заявки создаются raw-продукт, локальный processing job и final-продукт.
Допустимые команды включают slew, acquisition, processing и передачу.
Без шлюзов продукт доставляется напрямую; со шлюзами доступны camera → gateway
и gateway → ground. Все заявленные camera/gateway пары требуют уже заданных
DTN links: новые связи не выдумываются. Многошаговая mesh-маршрутизация и
перенос незавершённого processing workspace не добавляются этим конструктором.

Покрытие проверяет существующий native geometry kernel:

```text
coverage = area(AOI ∩ union(acquired footprints)) / area(AOI)
coverage >= min_fraction
```

Площадь считается в локальной equal-area проекции с existing geodesic
densification. Это дискретизированная footprint-модель, не доказательство
непрерывного покрытия или качества реального сенсора. Выполнение также
зависит от native pointing, времени, памяти, CPU, питания, тепла, связи и
подтверждения наземной доставки. Продукты — metadata-surrogates, не изображения.

## Использование

```python
from space_env.tasks.geodata_mission import (
    compile_geo_mission, verify_geo_mission, run_geo_mission,
)
from space_env.industrial.workbench import save_mission, verify_mission

case = compile_geo_mission(geojson, source, scene, specification)
verify_geo_mission(case)
record = run_geo_mission(case)
save_mission(record, "artifacts/my-geographic-mission")
verify_mission("artifacts/my-geographic-mission")
```

`verify_geo_mission` заново компилирует сохранённые входы и сравнивает весь
результат: одного пересчёта хеша после подмены координат недостаточно.
Это воспроизводимость объявленных входов, не независимая проверка их происхождения.
JSON roundtrip поддерживается. Бюджеты по умолчанию: 16 заявок, 256 решений;
верхние пределы — 64 заявки, 512 решений, 4 камеры, 4 шлюза и 3600 с deadline.
Действуют дополнительные native ограничения геометрии, каталога и sampling.
Компиляция проверяет контракты, но не доказывает выполнимость.

CLI компилирует case без запуска:

```bash
python -m space_env.tasks.geodata_mission \
  --geojson areas.geojson --source source.json --scene scene.json \
  --spec mission.json --output artifacts/geographic-case.json
```

Пути входов ограничены 16 MiB каждый; существующий output не перезаписывается.
Geographic case также можно загрузить в [Workbench UI/API](GEOGRAPHIC_WORKBENCH.md),
где действует отдельный HTTP budget 2 MiB. Полный пример со своими явно синтетическими входами:

```bash
python -m examples.modeling.geodata_mission_study \
  --output artifacts/my-geographic-study
```

## Агент и данные для SFT/RL

`run_geo_mission` использует существующий public-only bounded allocation
planner как `scripted_public` teacher. Он выбирает из текущего каталога;
не подстраивает географию, не обращается к LLM и не обучает модель.
Отклонённая scripted-команда немедленно прерывает этот helper с ошибкой,
чтобы runtime/sampling failure не выдавался за недостижимую миссию.
Низкоуровневый `IndustrialEpisode` по-прежнему поддерживает rejected calls
для оценки и обучения настоящих агентов.

`save_mission` выполняет source-bound replay и формирует episode, report,
timeline, RL JSONL и, если episode соответствует существующим требованиям
успешной демонстрации, SFT JSONL. Неуспешные миссии сохраняются для RL,
не становятся положительными SFT-примерами. Это эпизодические строки
существующего формата; отдельный тренер/конвертер провайдера не добавлен.

Для импортированных AOI добавляются `data-sources.json` и поле `data_sources`
в строки SFT/RL. Они содержат источник, лицензию, атрибуцию и хеш исходного
документа, без координат и скрытых IDs будущих заявок. Декларации сохраняются
и при ручном подключении importer AOI без builder metadata.
`verify_mission` заново выводит notices из scenario: подмена sidecar даже
с пересчитанным manifest отклоняется. Legacy bundles без geodata сохраняют
прежний состав. Сохранение notices не разрешает автоматически публикацию
производных данных: условия исходной лицензии остаются применимы.

## Проверяемые границы

Демонстрация использует один явно синтетический аппаратный/орбитальный
fixture и три условия географии: маленькая доступная область, противоположная
сторона Земли и область с доступным центром, но недостаточным покрытием.
Во всех трёх одинаковы assets, горизонт 20 с и quality grid 5 км.
Крупная сетка объявлена для coverage-only теста без quality requirement;
это не проверка пространственной точности quality-модели. Реальные OSM
выгрузки, тайлы, изображения, terrain и полётная телеметрия не используются.

`run_geo_mission(..., include_evaluation=True)` дополнительно возвращает
native request/artifact diagnostics **после** завершения решений teacher.
Они сохраняются отдельно от agent-facing observations и training rows.
Отрицательная большая область должна завершиться с `coverage_requirement`,
а не с исчерпанием sampling/call budget.

Загрузка case и AOI с атрибуцией в UI/API описана в [Geographic Workbench](GEOGRAPHIC_WORKBENCH.md).
Многосъёмочные [мозаики и геометрический остаток](GEOGRAPHIC_MOSAICS.md) реализованы отдельно.
Следующие отдельные блоки: разные публичные орбиты/даты с infeasibility outcomes; adaptive gap reacquisition и revisit
на длинном горизонте; независимые geometry comparisons; benchmark настоящей
LLM на held-out географии. Этот блок сам по себе их не закрывает.

Локальная приёмка: [GEOGRAPHIC_MISSIONS_V1](acceptance/GEOGRAPHIC_MISSIONS_V1.json),
114 тестов, три replay-verified source bundles (3 RL / 1 SFT), отдельный
installed-wheel запуск и совпадение CLI case с исходной компиляцией.
Исторические receipts фиксируют конкретную версию исходников, не автоматически
подтверждают последующие изменения.
