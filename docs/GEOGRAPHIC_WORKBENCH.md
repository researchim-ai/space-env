# Географические миссии в Workbench

Workbench принимает [географические миссии](GEOGRAPHIC_MISSIONS.md) и
показывает их на странице `/mission-workflows`. Встроенные восемь presets
сохраняются. Импортированный case исполняется тем же native runtime,
через существующий JSON tool, revision, бюджет и provenance lock.

[Мозаичные case](GEOGRAPHIC_MOSAICS.md) загружаются тем же способом:
schema `space-env.geodata-mosaic/1` либо inputs с вложенной `mission`
в specification. На карте выбираются участки, показываются parent union
и остаток; счётчик многосъёмочных групп отражает мозаики, а не число кадров.

[Adaptive case](GEOGRAPHIC_ADAPTIVE.md), schema `space-env.geodata-adaptive/1`,
принимается тем же UI/API. Inputs specification содержит `candidate_edge_m`.
Baseline сначала может выдать online request_gap, затем native команды;
счётчик отражает parent AOIs по ACK coverage. На карте показан последний
запрошенный target. Режим residual_basis и patch budget объявлены явно.

## Запуск и загрузка

Установите зависимости reference и coverage. Из checkout:

```bash
python -c 'from space_env.api.server import serve; serve("127.0.0.1", 8895)'
```

Откройте [Mission Workbench](http://127.0.0.1:8895/mission-workflows).
В разделе «Своя географическая миссия» выберите JSON-файл. Поддерживаются:

- Compiled case из `python -m space_env.tasks.geodata_mission`.
- Объект с четырьмя ключами `geojson`, `source`, `scene`, `specification`.
- Тот же объект в единственном поле `inputs`.

Пример исходных JSON можно получить из checkout без сетевого доступа:

```python
import json
from examples.modeling.geodata_mission_study import inputs

geojson, source, scene, specification = inputs("reachable")
with open("my-geographic-inputs.json", "w") as f:
    json.dump(dict(geojson=geojson, source=source,
                   scene=scene, specification=specification), f)
```

Это явно синтетическая демонстрация, не реальные OSM данные. Для своего
сценария передайте свои разрешённые геоданные и объявленные assets.
Существующие requests/jobs/products должны быть пусты: импорт не стирает
исполняемую миссию и не объединяет два runtime.

Сервер заново компилирует case из сохранённых входов. Изменение координат
с пересчитанным seal не заменяет compile replay. Ошибка импорта не занимает
слот сессии и не резервирует creation key. При закрытии слот освобождается.
Загруженные данные не записываются по произвольным путям на сервере.

Для case важно сохранить JSON numeric tokens: Python `1.0` и `1` имеют
разные canonical hashes. UI проверяет форму объекта, но отправляет исходный
JSON внутри нового envelope, не сериализуя его числа повторно через JS.
Скачивание episode и training также сохраняет исходный ответ сервера без
JS parse/stringify: seal и canonical representation обучающих строк не теряются.
Внешние клиенты тоже должны сохранять эту запись либо передавать исходные
inputs для новой компиляции; нельзя обходить mismatch отключением seal.

## Что отображает карта

У каждой выбранной части есть отдельная локальная WGS84 ellipsoidal LAEA
проекция с собственным anchor. Контур получен из того же `domain(aoi)`,
что используется native coverage kernel: с geodesic densification и holes.
В API поле называется `geometry_m`, координаты в **метрах**, не lon/lat.
Нельзя передавать их напрямую в обычный GeoJSON map слой как WGS84.

Карта показывает контур, площадь и acquisition target с WGS84 координатами,
anchor и шкалу расстояний. Доступны выбор области, zoom/reset, перетаскивание
и управление стрелками. Числовой масштаб вычисляется из native metre
coordinates, декоративная сетка не задаёт фиксированный километрический шаг.
Y — ось проекции, не обещание истинного географического севера в любой точке.
Каждая область автоматически вписывается отдельно; разные anchors не
смешиваются в одной координатной плоскости. Антимеридиан обрабатывает
native projection, а не прямоугольник из минимального/максимального longitude.

Обновление: [публичное покрытие](PUBLIC_COVERAGE.md) добавляет отдельные
голубой acquired и зелёный destination-ACK delivered слои, проценты и
переключатели. Нейтральный контур показывает цель; его площадь сама по
себе не является результатом съёмки. Карта не выдаёт площадь заявки за площадь снимка,
не рисует выдуманные орбиты/фотографии и не обращается к внешним тайлам.
Реальные ground tracks, raster imagery и terrain
в этом блоке не добавлены. Источник, атрибуция, дата и лицензия видны рядом
с картой. Ссылки разрешены только для HTTP(S); URN показывается текстом.

Области фильтруются по уже видимым native request IDs. До release будущая
заявка не раскрывает feature ID, AOI ID, контур или target через geography.
Декларации источников и общий размер публичного service contract могут быть
известны заранее. Контуры geography остаются операторским view;
материализованное [coverage](PUBLIC_COVERAGE.md) включается и в observations
агента для geographic workflows, с отдельной причинной фильтрацией.

## API

Создание из исходных входов:

```python
payload = {
    "creation_key": "my-geographic-mission-1",
    "inputs": {
        "geojson": geojson,
        "source": source,
        "scene": scene,
        "specification": specification,
    },
}
# POST /api/mission-workflows/geographic
```

Альтернатива — `{"creation_key": "...", "case": compiled_case}`.
Нужен ровно один источник, `case` либо `inputs`; лишние envelope keys
отклоняются. Максимальный HTTP body geographic route — 2 MiB, включая
envelope. Для остальных Workbench POST routes остаётся 128 KiB.
Это ниже файлового лимита offline CLI: большой offline case не обязательно
можно загрузить через HTTP. Реестр общий: максимум восемь in-memory сессий.
Повтор exact payload/path с тем же creation key возвращает прежнюю сессию;
изменение тела или переход на другую create route даёт 409.

Дальше используются обычные `/api/mission-workflows/{id}` routes:
`GET`, `POST /baseline-step`, `POST /step`, `GET /episode`, `POST /close`.
В public view появляется `geography` с видимыми regions и source notices.
Привилегированная исходная configuration туда не возвращается.

Новый `GET /api/mission-workflows/{id}/training` возвращает после окончания:

```json
{
  "schema": "space-env.workbench-training/1",
  "verified": {"valid": true, "success": true, "kind": "native_campaign", "calls": 6},
  "rows": {"rl": {}, "sft": {}}
}
```

Объекты rows в примере сокращены. На практике это существующие полные
эпизодические строки экспорта. У неуспешной/недопустимой демонстрации SFT
может отсутствовать; RL сохраняет отрицательный результат. До завершения
route отвечает 409. Первая выгрузка выполняет native replay через
`prepare_training`; повтор возвращает глубокую копию кэша одного immutable
terminal episode, без повторного исполнения и обучения. Source notices
сохраняются внутри каждой строки. Аналог в Python — `training_export()`.

UI скачивает этот объект как `space-env-verified-training.json`. Для JSONL
сохраните нужный `rows["rl"]` / `rows["sft"]` одной строкой JSON + newline,
либо используйте existing `save_mission` для полного проверяемого bundle.
Модель, токенизация, оптимизатор и обучение этим запросом не запускаются.

При rejected baseline tool call UI останавливает автозапуск и сообщает об
ошибке; sampling/runtime failure не объявляется невозможностью миссии.
Раннее завершение по max_calls всё ещё является отдельным отрицательным
результатом с `call_budget_exhausted`, не доказательством infeasibility.

## Границы и приёмка

Это trusted local tool, не multi-tenant service: сессии в памяти,
creation/replay сериализованы одним registry lock, persistence и auth
для Workbench не добавлены. Trainer routes доступны доверенному оператору
после terminal, в том числе после call budget; они не входят в tool schema.
Закрытие/перезапуск удаляет состояние. Лицензия карты не становится
лицензией кода: сохранённая декларация не доказывает права на публикацию.

Локальные тесты проверяют повтор/конфликт/лимиты, подмену case, release
isolation, отказ до terminal, deep-copy export и положительный/отрицательный
native результат. Headless browser проверяет upload с float seal, реальное
исполнение, download SFT/RL, holes, масштаб/keyboard pan и мобильную ширину.
Синтетические fixtures не являются валидацией реального спутника.

Воспроизводимый browser smoke из checkout (требуется Playwright с Chromium):

```bash
python -m examples.modeling.geographic_workbench_ui \
  --base-url http://127.0.0.1:8895 --output artifacts/my-workbench-ui
```

Для своего Chromium можно передать `--browser-executable /path/to/chrome`.
Каталог результата должен быть новым. Скрипт работает только с loopback
HTTP origin, создаёт/закрывает собственные сессии, сохраняет screenshots,
скачанные episode/rows и выполняет независимый локальный replay скачанного
файла с точным canonical сравнением SFT/RL. Это ручной локальный запуск,
автоматический CI не добавлен.

Приёмка 23 ноября 2026: **127 тестов** (13 новых и 114 regression),
headless UI с сохранёнными episode/training downloads и четырьмя screenshots,
installed-wheel API → native execution → training replay. Все четыре UI
assets совпали с checkout; внешних запросов из браузера не было.
Хеши и результаты: [GEOGRAPHIC_WORKBENCH_V1](acceptance/GEOGRAPHIC_WORKBENCH_V1.json).
