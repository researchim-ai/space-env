# Полученное покрытие: наблюдения агента, карта и экспорт

Геометрическое покрытие native acquisition доступно в публичных наблюдениях
и Workbench. Это представление существующих результатов физического ядра,
не новая модель камеры и не генерация изображений.

## Два разных результата

- `acquired`: историческое объединение геометрии материализованных продуктов,
  включая consumed/discarded. Raw, обработка и relay не увеличивают площадь
  повторным учётом. История не означает доступность продукта в текущей памяти.
- `delivered`: объединение геометрии продуктов со статусом delivered,
  публичным inventory ACK и соответствующей destination заявки.
  Переданные биты без ACK и ACK другого назначения не подходят.

В обоих случаях геометрия clipped к AOI, в его локальной LAEA проекции,
в метрах. Binding `aoi_sha256` проверяется относительно публичного AOI.

```text
C = union(materialized product geometries clipped to this AOI)
fraction = min(1, area(C) / area(AOI))
```

Используется native `merge_coverage`: union вместо суммы площадей.
`sources` сохраняет lineage исходных acquisition products; sample count
одного raw не удваивается при обработке и передаче. `has_evidence=false`
с пустым polygon означает отсутствие завершённой съёмки, а не доказательство
недоступности. Материализованный пустой footprint имеет evidence, но площадь 0.

Полное геометрическое покрытие не означает выполнение заявки: отдельно
действуют quality/observation criteria, deadline и полная доставка нужных
продуктов. Даже ACK частичного по площади продукта может завершить заявку
с `coverage_requirement`. UI сохраняет этот частичный результат.

## Причинная граница

Bridge читает только `runtime.observe(actor)` и `runtime.inventory(actor)`
для текущих акторов, не trainer report, truth или будущие траектории.
Заявки фильтруются по видимым IDs и release time. Будущие created products
не отображаются; future acquisition source или неверный AOI hash отклоняются.
Промежуточные samples незавершённой acquisition не публикуются этим слоем.

После материализации raw появляется acquired union; после processing
lineage сохраняется; delivered union появляется после ACK. Это
**централизованное ideal-local знание команды**, не распределённая
телеметрия с задержками и не знание отдельного изолированного спутника.

Обновление [mosaics](GEOGRAPHIC_MOSAICS.md): у acquired/delivered также
доступны `remaining_geometry_m` и `remaining_area_m2` — разность parent AOI
и известного union. `coverage.groups` объединяет видимые requests с одним
AOI и final product, когда их как минимум два; samples deduplicated по raw
sources. Это публичные агрегаты, а не скрытый будущий план. Остаток не
учитывает качество и не является автоматически созданной заявкой на пересъёмку.

## Включение, API и данные

В `CampaignConfiguration` добавлен строгий bool `publish_coverage`,
по умолчанию false. Legacy presets не получают новый observation payload.

```python
from space_env.industrial.campaign import AgentCampaignSession
session = AgentCampaignSession({**configuration, "publish_coverage": True})
coverage = session.observe()["coverage"]  # space-env.public-coverage/1
```

`MissionWorkbench.from_geographic_case(case)` включает наблюдательный флаг
после проверки case. Исходная scene не меняется; normalised initial
configuration эпизода содержит `publish_coverage=true` для точного replay.
`run_geo_mission` включает его по умолчанию; можно передать
`publish_coverage=False`. Сохранённый формат case компилятора не меняется.

`view["coverage"]` содержит `at_sec`, scope и released requests.
У заявки есть AOI ID/hash, площадь, required_fraction и две структуры:
has_evidence, geometry_m, covered area, fraction, sample_count, sources,
product_ids. Это локальные метры, не WGS84 lon/lat.
`geography.regions[i].coverage` связывает те же данные с контуром карты.

Coverage входит в tool observations/messages, поэтому replay-verified
SFT/RL сохраняет причинные snapshots. Timeline и report добавляют coverage
при его публикации; bundle verifier проверяет их через native replay
и повторное построение summaries/rows. Пересчитанный seal не разрешает
подмену fraction. Source/licence notices геоданных сохраняются.

## Карта и проверка

Контур AOI нейтральный. Голубой слой — acquired, зелёный — delivered;
они включаются независимо. Панель показывает проценты, порог, sample count
и отсутствие capture/ACK. Переключение отображения не влияет на физику.
Holes и polygonal components GeometryCollection сохраняются.

В синтетическом reachable fixture raw появляется на t=2 с, ACK — на t=6 с.
Качество использует явно объявленную сетку 5 км; аппаратура не откалибрована.
Модель остаётся дискретизированной rectangular-footprint union с existing
kernel. Ошибки между samples, terrain, radiometry, usable-quality coverage
и непрерывная гарантия здесь не решаются. Реальные OSM/снимки не скачиваются.

Browser smoke из [Geographic Workbench](GEOGRAPHIC_WORKBENCH.md) проверяет
отсутствие слоя до capture, acquired до ACK, delivered после ACK, toggles
и replay downloaded episode/rows. Тесты также покрывают дубликаты lineage,
неверную destination, future sources, release isolation и resealed forgery.

## Локальная приёмка, 23 ноября 2026

137 тестов прошли: 10 новых coverage tests и 127 regression.
Три сохранённых native эпизода и проверенные bundles дали 3 RL / 1 SFT:
reachable — acquired/delivered 100%; far-side — без съёмки/доставки;
too-large — около 11,033% acquired/delivered при требовании 95%, native
`coverage_requirement` и отсутствие SFT. Исчерпания call budget нет.

Browser проверил отдельные стадии capture/ACK, toggles, holes, мобильную
ширину и независимый replay скачанного episode с точным сравнением rows.
Installed wheel принял прежний v1 case и воспроизвёл те же стадии;
410 Python source files и четыре UI assets совпали с checkout.
Повторная приёмка большой отрицательной трассы выполнена отдельными
save/verify процессами после прерывания длинного study job; сохранённый
результат не подменялся и пороги не ослаблялись.
Хеши и результаты: [PUBLIC_COVERAGE_V1](acceptance/PUBLIC_COVERAGE_V1.json).
