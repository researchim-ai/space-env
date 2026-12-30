# Адаптивная пересъёмка по геометрическому остатку

`space_env.tasks.geodata_adaptive` и `AdaptiveCoverageSession` добавляют
онлайн-заявки на одном непрерывном native runtime. В отличие от фиксированной
[мозаики](GEOGRAPHIC_MOSAICS.md), полный набор capture/processing obligations
не задан заранее: новый request и job появляются только по записанному
решению агента `request_gap` на основе текущих публичных данных.

## Что происходит

1. При компиляции импортируются parent AOIs и объявляется ограниченный банк
   точек наведения. В native scene нет начальных requests/jobs/products.
   Камеры, орбиты, станции и ресурсы остаются caller-supplied.
2. После release агент видит coverage objective и разрешённое предложение
   новой съёмки. Координаты не поступают произвольным текстом от модели.
3. Controller выбирает ещё не использованную candidate cell с наибольшей
   площадью пересечения с текущим остатком. Seed — исходный interior point;
   остальные точки получены LAEA grid clipping с учётом holes.
4. `request_gap` создаёт ровно один native request и одно processing job
   через существующий `request_added`. Это **не** инъекция готового продукта:
   raw появится только после физически исполненной acquisition.
5. Агент выбирает из текущего каталога slew/imaging/transform/downlink,
   сохраняющего native pointing, memory/workspace, CPU, power/thermal, RF
   и ACK checks. Выполненные продукты и история не сбрасываются.
6. Parent objective достигается только при destination-ACK union coverage
   не ниже исходного `mission.min_fraction` до deadline.

Точка candidate может уже лежать в покрытой части, когда её cell ещё
пересекает остаток: footprint камеры имеет площадь. Поле
`target_inside_residual` явно показывает это. Cell не подставляется вместо
реального footprint и не является прогнозом покрытия после команды.
Actual union по-прежнему получается из native materialized products.

## Два режима планирования

`residual_basis="acquired"` по умолчанию разрешает следующую заявку после
материализации capture, пока обработка/доставка предыдущего продукта ещё
выполняется. Новый запрос блокируется до появления evidence последнего
активного capture. Когда pending work закончилась, остаток снова берётся
по **доставленным** продуктам. Утраченная или не доставленная история
acquired не даёт parent credit.

`residual_basis="delivered"` сериализует заявки до завершения предыдущих
native obligations и строит новые предложения по ACK-остатку. Такой режим
может потерять короткое окно наблюдения; это допустимый отрицательный исход,
не причина скрыто двигать орбиту, ослаблять цель или добавлять продукты.

Если acquired union уже достаточен, controller ожидает обработку/доставку,
а не объявляет успех. Если pending work заканчивается без достаточного ACK
покрытия, может быть выдан новый запрос по delivered residual в пределах
оставшегося банка и бюджета. Deadline, max_patches и отсутствие candidates
ограничивают эту стратегию; гарантии достижимости или оптимальности нет.

## Parent и child — разные обязательства

У отдельного patch есть явно объявленный `patch_min_fraction` (по умолчанию
1%) для native partial-product acceptance. Parent сохраняет, например, 95%.
Выполнение child, сумма площадей кадров или acquired-only coverage не
заменяют parent criterion. Reward, terminal success и eligibility SFT
используют parent destination-ACK union. Это новый declared geometric
objective, а не обход native whole-area требования фиксированной мозаики.

Quality-aware parent residual в этой версии не задан. Typed sensor model
может создавать evidence, но parent score здесь геометрический, без
радиометрии, usable-quality certification и stitching изображений.

## Безопасность исполнения и replay

Вся операция — fork текущего MissionRuntime: native request creation,
command execution, advance и построение следующего public view проверяются
до commit. Ошибка после расхода ресурсов в candidate state не изменяет
живые продукты, clock, request graph или caches controller. Fork сохраняет
предыдущие ledgers/RNG/aliases; это не reset из начальной scene.

Банк привязан к native target IDs/WGS84 coordinates и parent LAEA geometry.
В tool нет полей для произвольных событий, координат, goals или продуктов.
Один pending capture и глобальный patch budget ограничивают рост DAG.
Native команды обрезаются по оставшемуся declared deadline window;
реальная acquisition duration, переданные биты и ACK всё равно проверяются
ядром. Завершённые ACK radio windows можно освобождать; этот cancel intent
не отменяет активные capture/CPU операции.

Каждый patch записывает время создания, candidate ID, `basis_kind` и хеш
конкретного публичного coverage snapshot. Checkpoint replay воспроизводит
те же online requests и native mutations. Resolved proposals не вычисляются
по trainer truth, будущим contact windows или результатам скрытого rollout.
Это централизованное ideal-local наблюдение команды, не delayed distributed
telemetry и не сертифицированный план управления реальным аппаратом.

## Запуск

```json
{
  "mission": {
    "cameras": ["a"],
    "destination": "Ground",
    "deadline_sec": 20.0,
    "min_fraction": 0.95,
    "max_calls": 128
  },
  "candidate_edge_m": 10000.0,
  "max_candidates": 32,
  "max_patches": 4,
  "residual_basis": "acquired",
  "patch_min_fraction": 0.01
}
```

```bash
python -m space_env.tasks.geodata_adaptive \
  --geojson areas.geojson --source source.json --scene scene.json \
  --spec adaptive.json --output artifacts/my-adaptive-case.json
```

Пределы v1: одна камера, direct ground delivery, до 16 parents, 64 candidates
суммарно, 16 patches суммарно и existing native budgets. Candidate edge
100–100000 м обязателен. Превышение лимитов отклоняется без усечения.
Это фиксированный банк, не генерация произвольной новой точки внутри gap.
Исчерпание банка не является доказательством физической infeasibility.

Case `space-env.geodata-adaptive/1` принимает тот же Workbench UI/API.
Для четырёх inputs API распознаёт `candidate_edge_m` в specification.
`verify_geo_adaptive` заново компилирует исходные входы и не принимает
пересчитанный seal после подмены цели, банка или геометрии.
В Python используются `MissionWorkbench.from_geographic_case(case)`
или `run_geo_mission(case)`; public coverage обязательно для этого controller.

Наблюдение содержит `native`, `coverage.groups` по parents и `adaptive`
с proposals/patch history. До release parent IDs, bank proposals и геометрия
не публикуются. На карте показаны parent union, остаток и последний
запрошенный target; счётчик — выполненные области. Timeline/report,
terminal-only training download и SFT/RL сохраняют причинные online решения
и source/licence notices. Negative outcomes остаются в RL без positive SFT.

```bash
python -m examples.modeling.geographic_adaptive_study --output artifacts/my-adaptive
python -m examples.modeling.geographic_workbench_ui --adaptive \
  --base-url http://127.0.0.1:8898 --output artifacts/my-adaptive-ui
```

Browser smoke требует Playwright/Chromium, поддерживает
`--browser-executable /path/to/chrome` и выполняет independent replay
скачанного episode с точным сравнением SFT/RL rows. CI не добавлен.
Все демонстрации явно синтетические, без скачивания OSM, изображений,
LLM inference/training и полётной калибровки.

## Локальная приёмка, 23 ноября 2026

162 теста прошли: 13 новых, включая отдельную проверку ACK-serial blocking,
и 149 regression. Проверены no-product creation при выпуске заявки,
rollback после native advance, stale/idempotent calls, source-bound
checkpoint replay, release isolation и отказ resealed public-progress forgery.

На фиксированной синтетической AOI и тех же assets/mission parameters:
seed-only budget дал 63,009% доставленного покрытия и отрицательный итог;
pipeline создал три заявки в t=0, 3, 7 с и доставил 99,8755% к t=17 с.
Parent threshold в обоих случаях 95%; call budget не исчерпан.
Подготовлены два verified RL episodes и один eligible SFT episode.

Headless browser исполнил положительный workflow, затем independently
replayed скачанный episode и точно сравнил training rows. Проверены карта,
parent counter, holes и мобильная ширина. Финальные подписи radio reclaim
и direct delivery дополнительно проверены render-only smoke по сохранённому
публичному terminal view.
Installed wheel проверен на трёхшаговом prefix: compile replay, native
request/capture, checkpoint restore и RL export с явным call-budget cutoff.
Это не полный successful installed rollout; полный успех проверен в source/UI.
413 Python sources и четыре UI assets совпали с checkout.
Хеши и результаты: [GEOGRAPHIC_ADAPTIVE_V1](acceptance/GEOGRAPHIC_ADAPTIVE_V1.json).
