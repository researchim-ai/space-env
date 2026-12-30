# OpenStreetMap и реальные геоданные в космической среде

Проверка официальных условий: 20 ноября 2026. Это описание интеграции
и применимых правил источников, не заключение об очистке прав на конкретный
коммерческий dataset или модель.

## Что разрешено и что нужно учитывать

OSM разрешает коммерческое использование данных. Данные распространяются
под ODbL 1.0: требуется атрибуция, а публичное использование производных
баз связано с share-alike и предоставлением соответствующей базы/изменений.
Для Produced Work и Derivative Database условия различаются; публикация
результата из производной базы тоже может включать обязанность предоставить
её по разделу 4.6. Смотрите [copyright](https://www.openstreetmap.org/copyright),
[официальный FAQ](https://osmfoundation.org/wiki/License/Licence_and_Legal_FAQ)
и [ODbL §§4.4–4.6](https://opendatacommons.org/licenses/odbl/1-0/).

ODbL регулирует базу данных; импорт OSM сам по себе не переводит весь код
симулятора в ODbL. В проекте остаётся отдельная лицензия кода, а у источников
данных — собственные notices. Разделение файлов полезно для учёта, но само
по себе не решает юридическую классификацию смешанной базы.

OSMF отдельно рассматривает ML: substantial extraction для training dataset
считается Derivative Database, публичное использование требует ODbL;
для обученной модели предусмотрена атрибуция в документации. Обычные
предсказания в описанном OSMF примере не подпадают под ODbL, но восстановление
существенной части исходной базы — иной случай. Это не универсальное
разрешение для любого SFT/RL корпуса или memorizing model:
[официальный ML-раздел](https://osmfoundation.org/wiki/Licence/Attribution_Guidelines#Machine_learning_models).

Для коммерческой публикации конкретного корпуса нужно отдельно определить,
что он переносит из OSM и является ли производной базой / Produced Work.
Нельзя автоматически маркировать все производные полигоны и сообщения
как Apache-2.0 только потому, что так лицензирован код проекта.

Публичные серверы тайлов — отдельный сервис. Массовое скачивание и offline
prefetch с `tile.openstreetmap.org` запрещены; для публичных vector tiles
действует отдельная политика с аналогичным запретом bulk loading.
Генератор обучения должен использовать локальные данные/собственный рендер
или провайдера с подходящими условиями, а не обход карты headless-ботом:
[raster policy](https://operations.osmfoundation.org/policies/tiles/),
[vector policy](https://operations.osmfoundation.org/policies/vector/).

## Для чего это нужно нашему симулятору

Векторные области дают реальные контуры целей: промышленная площадка,
порт, здание, водоём, участок застройки. На их основе можно ставить задачи
съёмки и повторного наблюдения, измерять покрытую площадь, выбирать аппараты
и планировать обработку/доставку данных. Это географический контекст, а не
гарантия выполнимости заявки для выбранной орбиты и камеры.

OSM не заменяет источники спутниковых изображений, terrain/DEM, модель
радиометрии или реальные измерения. У снимков и подложек сторонних сервисов
свои условия. Наличие слоя на карте не означает права экспортировать
его в training data.

## Реализованный первый слой: GeoJSON → native AOI

`space_env.integrations.geodata` импортирует локальный RFC7946
FeatureCollection в WGS84 (`[longitude, latitude]`), содержащий Polygon /
MultiPolygon. Поддерживаются holes, multipart parts и локальные полигоны
через антимеридиан. Все features импортируются или отклоняется весь input;
геометрия не исправляется скрыто и неподдерживаемые типы не пропускаются.

Для каждого feature нужен стабильный `id` или `properties["@id"]`.
Сохраняются part index, выбранные семантические tags, provenance,
атрибуция и ссылка на лицензию. OSM declaration требует `ODbL-1.0`,
соответствующую ссылку и упоминание OpenStreetMap. Объявление пользователем
не доказывает происхождение файла или наличие всех необходимых прав.

Результаты — обычные `AreaOfInterest`, совместимые с существующим
`coverage_from_samples` и native lifecycle area requirements. Внутри уже
применяются geodesic densification, equal-area projection, топологические
проверки и radius budget 1000 км от anchor. Multipart feature использует
общий anchor; пересекающиеся внутренности частей отклоняются. Внешние
GeoJSON coordinates остаются WGS84; внутреннюю clipped geometry в локальных
метрах нельзя отображать как lon/lat.

Бюджеты: до 16 MiB канонического JSON, 256 features, 512 AOIs,
64 parts на feature и 50000 исходных vertices суммарно. Действуют также
более узкие native бюджеты rings/densification. Points/LineStrings,
автоматические buffers дорог, `.osm/.pbf` parsing, rasters и сетевые загрузки
не включены. Нужен заранее подготовленный polygon GeoJSON export.

Source-document hash относится к **каноническому входному GeoJSON**, а не
к bytes исходного `.pbf`. Bundle содержит версии geometry engine и seal;
`verify_geodata` повторно импортирует исходный документ с ожидаемой source
declaration. Notices также включены в поле `aoi.source`, чтобы извлечённый
AOI сохранял связь с происхождением. Для публикации это не заменяет
соблюдение условий лицензии и предоставление нужной базы/изменений.

## Использование

Установите зависимости геометрии проекта (`space-env[coverage]`). Пример
описания **реального OSM-экстракта** — подставьте его действительный URL
и timestamp, не используйте фиктивные значения как подтверждение прав:

```json
{
  "provider": "openstreetmap",
  "source_url": "https://example.org/your-actual-osm-export.geojson",
  "snapshot_utc": "2026-11-20T00:00:00Z",
  "license_id": "ODbL-1.0",
  "license_url": "https://opendatacommons.org/licenses/odbl/1-0/",
  "attribution": "© OpenStreetMap contributors"
}
```

```bash
python -m space_env.integrations.geodata region.geojson \
  --source source.json --output artifacts/region-areas.json
```

```python
from space_env.integrations.geodata import import_geojson, verify_geodata
from space_env.reference.area_coverage import AreaOfInterest

bundle = import_geojson(geojson_document, source_declaration)
verify_geodata(bundle, geojson_document, source_declaration)
areas = [AreaOfInterest.model_validate(row["aoi"]) for row in bundle["areas"]]
```

Оригинальный export и notices нужно хранить рядом с результатом. Не заменяйте
исходные данные синтетическими и не выдавайте GeoJSON-import за полученную
телеметрию. В текущих тестах используются только искусственные полигоны;
ни реальная OSM-выгрузка, ни тайлы автоматически не скачивались.

## Следующие шаги

1. Выбор семантических объектов и преобразование в requests с явными
   deadline, приоритетом и требованиями к coverage/resolution/revisit.
2. Связь с пользовательскими орбитами/сенсорами: недоступный объект должен
   оставаться невыполнимым, без перемещения цели под boresight.
3. Отрисовка объектов и footprints в UI с видимой атрибуцией и заменяемым
   tile provider. Для offline обучения — локальные данные и разрешённый рендер.
4. Перенос notices/lineage через mission episodes и dataset bundles с
   явной политикой выпуска OSM-derived данных отдельно от иных слоёв.

Сейчас importer не подключает произвольную область к конструктивным
Workbench-пресетам автоматически и не меняет их цели. Это самостоятельный
проверенный географический слой для следующего mission builder.

## Выполненная проверка

Прошли 52 локальных теста: 20 новых importer/provenance tests и 32 existing
area-coverage tests. Проверены holes, multipart topology, антимеридиан,
неподдерживаемые геометрии/CRS, некорректные кольца, budgets, source notices
и отклонение изменённого bundle даже после пересчёта seal.

CLI импортировал явно синтетический polygon с отверстием. В установленной
wheel получен идентичный bundle и идентичный результат native coverage
(fraction ≈ 0,99999999856; это расчёт существующего sampled geometry kernel,
а не гарантия точной непрерывной площади). Исходные файлы, bundle, JUnit,
wheel и smoke находятся в ignored `artifacts/osm-geodata-20261120`.
Сводка с hashes: `docs/acceptance/OPEN_GEODATA_V1.json`.

Ни OSM-экстракт, ни тайлы, ни imagery не скачивались; SFT/RL episodes из OSM
в этом блоке не генерировались. Лицензионная lineage пока относится к AOI
bundle и должна быть подключена к mission/dataset builder отдельно.
