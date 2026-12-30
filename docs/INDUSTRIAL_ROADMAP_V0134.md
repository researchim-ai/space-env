# Space-env 0.134: от набора моделей к промышленной платформе миссий

Текущая очередь реализации: [B01–B12](INDUSTRIAL_AI_SIMULATOR_PLAN.md).
Этот документ сохраняет исходный аудит и его развитие; новые пакеты закрываются
по критериям единого плана, а не по нескольким параллельным спискам.

Дата: 30 октября 2026. База: `1e5a9f6`, версия `0.134.0`, чистое рабочее дерево
до аудита. Подтверждения: [V0134_STATE.md](audits/V0134_STATE.md),
[диагностика](audits/v0134_probe_results.json), [инвентаризация](audits/v0134_inventory.json).
Это аудиторская рамка исходного этапа. Предыдущие планы 0.93/0.98 сохраняют историю требований.

Актуализация 31 октября: исходные числа и диагнозы ниже относятся к аудиту
30 октября. Текущее исполнение отражено в [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).
Reference-профиль теперь включает dynamic operations, booking, thermal/TX quotas,
in-place processing, dependencies и bounded calendar qualification v9. Общая
миграция MissionWorld и промышленная квалификация остаются отдельными gates.
Полный pytest-профиль выполнен: 665 passed и один sandbox socket PermissionError;
тот же HTTP-тест отдельно прошел при разрешенном loopback. Это не непрерывный
green-run. [Точный протокол](acceptance/REFERENCE_CALENDAR_QUALIFICATION_V9_VERIFICATION.json).

> Разработка части P0 уже выполнена в рабочем дереве: см.
> [EXECUTION_V1.md](acceptance/EXECUTION_V1.md). Закрыты указанные там контракты
> длительности, reset/restore и JSON-экспорта; добавлено управление зарядкой смен.
> P0 и весь промышленный roadmap не объявляются завершёнными автоматически.
> Reference foundation теперь частично реализован отдельно от MissionWorld:
> [GCRS_REFERENCE_V1.md](validation/GCRS_REFERENCE_V1.md). Новые frame/time/orbit
> проверки не закрывают полную P1 миграцию или квалификацию всех сил/подсистем.

## 1. К чему приходим

Промышленный продукт для разработки, обучения и проверки агентов управления
миссиями группировок. Один причинно согласованный мир объединяет орбиту, борт,
связь, наземные ресурсы, полезную нагрузку, заявки и решения оператора.
Планировщики, RL/MARL и LLM получают объявленную информацию и исполняют проверяемые
команды. Итоговая полезность подтверждается продуктами, доставкой и ограничениями.

Первый профиль пилота: неоднородная LEO-группировка ДЗЗ с наземной доставкой и
перепланированием при ограничениях/отказах. Это гипотеза точки входа, а не уже
подтверждённый рынок. Отдельный эксплуатационный ЦУП и flight-qualified simulator
требуют дополнительных критериев и не объявляются результатом этого плана.

## 2. Что уже сделано

На исходном аудите: 144 модуля пакета, 37 зарегистрированных сред,
72 тестовых модуля, 358 тестов при сборе. На 31 октября — 168 модулей пакета,
666 тестов при сборе; новые reference Gym facades импортируются явно.
Эти числа показывают объём, не квалификацию.

По сравнению с 0.98 существенно расширены:

- Постоянные команды, продолжительные операции, станции/терминалы, snapshot/restore.
- RK4 со временем стадий, ERFA-функции, TEME/ITRS/GCRS utilities и reference report.
- Finite burn, подготовка/slew/settling, safe mode, обработка/сжатие/вытеснение памяти.
- Упрощённые облака/качество, геометрии заявок, SAR duty/energy, независимый спрос.
- Задержки измерений, awareness/FDIR, агентные tools, DTN/routing и orbital operations.
- Dict observation, параллельная обёртка, replay-verified записи, живые сессии Studio.
- Конфигурация CI fast/reference/full и ранее выполненные installed-wheel проверки.

Не создавать эти компоненты снова с нуля. Разделять существующий helper, его
включение в общий сценарий и квалифицированный профиль целой миссии.

## 3. Что пока отделяет от промышленного продукта

**Корректность исполнения.** Исходный аудит подтвердил превышение длительности
операции, неполный reset/restore и несовместимость Dict с rollout writer.
Эти контракты исправлены и покрыты регрессиями; см. EXECUTION_V1 и текущий статус.
Квалификация общего сценария, воспроизводимости и ресурсов требует полного
регрессионного прогона и независимых workload/physical проверок.

**Физическая согласованность.** Метка GCRF сейчас обозначает собственный кадр
Кауэлла с вращением GAST/полюса, не полноценный GCRS. Для одного вектора на эпохе
20 октября 2026 преобразования пакета и c2t06a расходятся примерно на 46 км в ECEF.
Это не оценка ошибки всех траекторий; это доказательство различия соглашений.
ERFA epv00 и старый узел каталога требуют единого frame/time контракта.

**Интеграция сложных моделей.** YAML v2 не описывает весь набор конфигураций борта,
измерений/отказов и fidelity. Geometry helpers ещё не заменяют накопление покрытия
полигона и сертифицированный stereo/revisit outcome. Паспорта реальных аппаратов
требуют provenance и калибровки, а не только опубликованного названия.

**Обучение.** Старый MissionDictEnv управляет первым аппаратом и наблюдает четыре скаляра;
Контракты ParallelFleet исправлены, но это еще не квалифицированный PettingZoo adapter.
Сокращённая SFT-запись без контекста и полных наблюдений не заменяет обучающий корпус.

**Масштаб и доставка.** Матрица `eval/load_report.py` размечена propagation_only.
Отдельно существует регрессионный EO-сценарий 16 аппаратов, 16 заявок и 72 часов
с проверкой доставки и причин unmet в `tests/test_tasking.py`. Это разреженная
нагрузка по числу заявок; она не квалифицирует тысячи конкурирующих задач.
Исходный дефект CI
устранен: full теперь обнаруживает все верхнеуровневые test_*.py, а reference
охватывает новые проверки. Большие исполняемые mission workloads, измерения
производительности и переносимость результатов остаются отдельными gates.

**Продукт.** Нет подтверждённой клиентской приёмки/сравнения, промышленного SLA
и полного описания совместимости. Это отдельные deliverables, не следствие номера версии.

## 4. Пакеты развития и критерии завершения

### P0. Восстановить доверие к контрактам исполнения

Приоритет: блокирующий. Основные пути: `simulation/world.py`, `commands.py`,
`parallel.py`, `snapshot.py`, `mission/session.py`, `rl/trajectories.py`, CI.

1. Превратить `v0134_probes.py` в failing regression tests; исправить причины.
2. Ввести единый event timeline для конца операции, AOS/LOS, outage, release,
   processing-ready/TTL/ACK, fault/recovery. Операция2с внутри step10с исполняется
   только2с; остаток шага следует объявленному idle/running режиму.
3. Snapshot обязан охватывать truth history, SensorStream RNG/cache, task registry,
   command batch, session revision и необходимые накопленные KPI. Rollback и fork
   не оставляют измерения из будущего или скрытое изменение повторного решения.
4. Reset создаёт/восстанавливает исходный мир, seed streams и список agents;
   корректно обработать done, остаток горизонта и пустое множество агентов.
5. Recursive serializer для Gym Dict/Tuple/arrays/scalars; action RNG отдельно
   seeded. Schema и lineage обязательны, молчаливое flatten запрещено.
6. Пересмотреть CI: contract suite, physics reference и полный pytest имеют
   реальные разные области; добавить scheduled/manual long suite с 4/16×72h.
   Не называть два smoke-файла полной регрессией. Не снижать assertions ради зелени.
7. Проверить суточную миссию32: статус сообщает18 сданных, тест требует≥30.
   Если изменение вызвано корректной физикой, обновить версионированный сценарий
   и заранее определённый expected outcome с объяснением. Иначе исправить регрессию.

Gate P0: полная регрессия без скрытых исключений; duration/dt invariance,
reset determinism, restore/fork parity, Dict rollout roundtrip. Накапливаемые
нарушения и дискретные outcomes совпадают; численные поля имеют явные допуски.

### P1. Явные кадры, время и воспроизводимая физика

Зависимость: P0 для сквозного результата. Пути: `core/frames.py`, `time.py`,
`sun.py`, `bodies.py`, `catalog/build.py`, `catalog/geometry.py`, `validation/`.

1. Разделить legacy-training frame и настоящий GCRS/GCRF reference profile.
   Вести явные frame tags. Нельзя выдавать одинаковую строку GCRF за разные системы.
2. Для reference выбрать согласованную цепочку GCRS↔ITRS, время UTC/TAI/TT/UT1,
   EOP и velocity/covariance transforms. Leap-second table и диапазон эпох — часть профиля.
3. Все r/v, Солнце/Луна, силы, атмосфера, освещение, LTAN/LTDN и станции согласованы
   в одном профиле. Опциональная установка ERFA не должна молча менять физику:
   manifest фиксирует backend; недостающая dependency явного профиля даёт ошибку.
4. Исправлять frame/model согласованность независимо от сохранения старого score.
   Старые задания оставить в legacy suite. Для нового профиля заново генерировать
   и версионировать трассы/цели, а не подбирать физику ради12/12.
5. Reference fixtures: несколько эпох/наклонений, r/v/6×6 transforms, наземная точка,
   AOS/LOS, тень, J2/drag/SRP/third-body и finite burn. Error budget задаётся до измерения.
6. Развести analytic sanity, внутренняя сверка формул и внешняя независимая валидация.
   Собственный disk integral полезен, но не заменяет внешний Pc corpus.

Gate P1: frozen reference data с источниками/лицензиями, measured error/tolerance,
capability report и миграция legacy→reference. Допуск короткой двухтелой600с дуги
не распространяется на perturbed сутки. Нужны validation arcs на24/72ч.

### P2. Конфигурируемая и калибруемая миссия

Зависимость: P0/P1. Пути: schema/catalog, capability models, engine, outcome.

1. Версионируемая схема миссии: начальные состояния и profiles, модель борта,
   stations/terminal capabilities, demand, sensors, faults, seeds и внешние данные.
   Строгая вложенная validation, finite/ranges, references и dependency cycles.
2. Все существующие prep/slew/processing/safe/finite-burn/SAR возможности доступны
   через публичный SDK и сценарий; тесты не зависят исключительно от приватных полей.
3. Capability registry моделей аппаратов: source/epoch/units/uncertainty/assumptions,
   profile applicability и ожидаемые traces. Калибровка сначала существующих моделей.
4. Полигон/полоса — накапливаемое покрытие с допустимым разрешением/качеством;
   revisit/stereo — набор связанных acquisitions с временем и направлением взгляда,
   а не только проверка «вмещается в один круг» или разности модулей углов.
5. RF/DTN: rate/latency/error, ACK/retry/idempotent custody, processing/TTL и
   half/full-duplex соединены общим executor; ресурсы/данные не возникают заранее.
6. Поэтапно выделить engine event scheduling, subsystems и product ledger через
   публичные интерфейсы, сохраняя parity. Не начинать с полного переписывания ядра.

Gate P2: три неоднородные модели в одной24ч миссии; ограничение энергии/памяти,
outage, processing, relay и срочная заявка реально меняют полезность и причины.
Balance/conservation и spectrum of feasible/infeasible outcomes проверены.

### P3. Настоящие среды и данные обучения

Зависимость: P0; fidelity promotion после P1/P2.

1. Один MissionEnv с entities vehicles/requests/stations/operations, masks и
   configurable capacities. Observation содержит информацию, достаточную для задачи,
   но не скрытые причины/teacher. Режимы full/partial observation явно разделены.
2. Реальный PettingZoo Parallel adapter optional extra, официальные API tests,
   agent lifecycle, seed/options/spaces, invalid actions и variable dt.
   Централизованный baseline и joint actions используют тот же executor.
3. LLM tools с JSON schemas, action validity, cost/latency/call budgets; ответы
   планов проверяются исполнением. Read-only forecast не мутирует состояние и историю.
4. Run artifact самодостаточен: schema, code/model/data hashes, initial config/state,
   observations/actions/tool calls/events, полные products/receipts, final state/KPI.
   Проверить перенос в другой каталог без исходного YAML и с недоступной сетью.
5. RL/SFT/preferences: входной контекст и доступная телеметрия, ответ/tool actions,
   failures, teacher/provenance, outcome и replay verification. Atomic shards,
   checksums, schema validation, повторяемая сборка и grouped split без leakage.
6. Обучить один воспроизводимый baseline на нескольких независимых сценариях;
   оценить held-out demand/epoch/fleet и fast→reference transfer. Не требовать
   победы RL, но честно публиковать результат и failures.

Gate P3: scenario→agent→dataset→replay→evaluation одной командой; Dict/MARL/LLM
paths проверены на целых эпизодах, включая reset, failure и restart.

### P4. Benchmark широких промышленных задач

Зависимость: P1–P3, семейства вводятся после gates соответствующих моделей.

Начальная продуктовая линейка:

- EO mission scheduling: quality/revisit/coverage и end-to-end delivery.
- Ground network scheduling: terminals, setup, outages и sharing.
- DTN routing: меняющийся граф, очереди, TTL, backlog и справедливость.
- Resource/FDIR: диагностика, safe/recovery и стоимость упущенной работы.
- Dynamic replanning: urgent request, потеря аппарата/ресурса, новые ограничения.
- Orbit maintenance/phasing/disposal: расход ресурса и влияние на расписание.
- Conjunction response: сообщения/неопределённость и независимая safety validation.

Для каждого семейства: generator независимого спроса, declared objective/safety,
feasible/infeasible fixtures, baseline planner и tiny exact/reference subproblem.
Добавить rolling-horizon solver с настоящим constraint model; heuristic сортировка
по сроку сама по себе не доказывает решение задачи оптимизации.

Разбиение по scenario lineage/region/epoch/fleet/demand; hidden holdout не доступен
teacher и подбору гиперпараметров. Все failures в знаменателе. Отдельно utility,
latency, quality, safety, runtime, memory, confidence intervals и sample count.

Gate P4: frozen suite версии, raw artifacts, честный multi-seed report. Smoke
регрессия и learning benchmark раздельны. Изменение физики требует rebaseline/version.

### P5. Масштаб, эксплуатация и Studio

Зависимость: P0/P2/P3.

1. Лестница реальных нагрузок:16 аппаратов/100 заявок/24ч,64/1000/24ч,
   затем256/10000 с горизонтом по измеренной feasibility; отдельно72ч endurance.
   Станции, выдача спроса, связь, planner и outcomes работают, не только request IDs.
2. Hardware/profile/graph/log policy фиксированы. Wall time, peak RSS, event count,
   reset/snapshot/replay, planner time и dataset throughput измеряются отдельно.
3. Сначала profile, затем кэш с invalidation, spatial screening, batching,
   process workers и bounded logs. После оптимизации повторять correctness gates.
4. Session tracks/frames и truth history имеют bounded retention/streaming;
   GET не возвращает бесконечно растущий архив. Пагинация, revisions, cancellation,
   lifecycle/delete сессий, quotas и проверяемое crash recovery.
5. Studio отображает actual planned/running/completed/failed events с правильными
   actor/time; request status не подменяет факт события. Timeline/Gantt,2D/3D,
   footprints, ресурсные конфликты и сравнение run доступны в одном workflow.
6. Installed-wheel matrix на поддержанных Python/OS; snapshot/data migrations,
   CLI/SDK contracts, dependency/profile locks и package/data/license completeness.

Gate P5: воспроизводимые load/endurance/install reports; длительная сессия с
ограниченной памятью, restart без потери outcomes и проверенный браузером workflow.

### P6. Проверка преимущества и клиентский пилот

Ориентиры: [BSK-RL](https://avslab.github.io/bsk_rl/api_reference/index.html)
документирует Gymnasium/PettingZoo, группировки и обмен; [Basilisk](https://avslab.github.io/basilisk/)
— моделирование аппаратов, Monte Carlo/HIL; [STK](https://ansys.synopsys.com/products/missions/ansys-stk)
— инженерный анализ миссий, сенсоров/связи и визуализацию. Это разные классы систем.
Сравнительных прогонов пока нет; отсутствие возможности на странице не доказывает
её отсутствие в продукте. Нельзя считать Python/RL/3D уникальным преимуществом.

Проверяемая гипотеза нашего преимущества: меньше времени на построение и отладку
агентной миссии, более прозрачное исполнение/данные и лучшее решение операционных
задач при согласованной точности и compute budget.

1. Выбрать совпадающий профиль/задачу; зафиксировать версии, physics, inputs,
   constraints, solver/agent budget, hardware и preprocessing до эксперимента.
2. Сравнивать качество при равном budget либо стоимость при равном качестве,
   воспроизводимость и время пользователя. Не сравнивать разные fidelity как равные.
3. Первое исследование —20 paired scenarios; достаточный объём уточнить по variance.
   Публиковать интервалы неопределённости, все failures и ограничения покрытия.
4. Пример целевого преимущества:≥20% в одной согласованной метрике без ухудшения
   safety,≥30% сокращения времени настройки/диагностики. Это цели, не результаты.
5. Провести пилот на разрешённых новых данных оператора, с его baseline и
   критериями. Развести исследовательский replay, offline deployment и hosted service.
6. До shared hosting: ownership/auth/isolation, secrets, quotas, backup/recovery,
   observability и support. Контракты, права на исходные данные и price discovery
   требуют работы пользователя с клиентом, агент не может их объявить выполненными.

Gate P6: pilot acceptance, измеренная полезность/стоимость и подтверждённый workflow.
«Промышленный» и «лучше» применяются к конкретному прошедшему gates профилю.

## 5. Следующее цельное поручение агенту

Выполнить **P0 целиком**: новые diagnostic cases → regression tests → исправления,
полная проверка CI покрытия и суточной миссии → acceptance report. Одновременно
описать P1 frame migration и error budget, не менять незаметно legacy геометрию.
Это один связный проход; P1–P6 — последовательная программа, а не обещание
автоматической квалификации/пилота за один запуск.

Артефакты реализации:

- `docs/acceptance/EXECUTION_V1.md`: gates, commands, версии и результаты P0.
- `docs/validation/FRAME_MIGRATION.md`: legacy/reference semantics и rebaseline.
- `docs/validation/REFERENCE_MATRIX.md`: model→fixture→source→tolerance→limits.
- `docs/benchmarks/MISSION_SUITE.md`: scope/splits/baselines и frozen comparison protocol.
- `docs/product/PILOT_SPEC.md`: согласованная постановка и критерии заказчика.

Эти пути — задания на создание, не существующие доказательства. Статус каждого
этапа вести как implemented/verified/blocked с реальными ссылками. Сохранять
совместимость через versioned profiles/adapters. Не коммитить и не пушить самостоятельно.

## Дополнение от 16 ноября 2026: агентные relay-кампании

Реализованы отдельные непрерывные четырёхаппаратные постановки:
[relay](RELAY_CAMPAIGNS.md), [переключение маршрутов](ROUTING_CAMPAIGNS.md)
и [задержанный маршрутный канал](ROUTE_TELEMETRY.md). Они используют native
custody, ресурсы, отказы и ground ACK; эпизоды предназначены для replay и
SFT/RL-экспорта. Это ограниченное подтверждение конкретных постановок,
не закрытие всех gate P0–P6. Исторические acceptance-файлы относятся к
своим версиям исходников и не перепривязываются к новой реализации.

Следующие крупные блоки в порядке зависимости:

1. Согласованные задержки графа, масок, событий и командных ACK с явными
   разрешениями информации; тест на два мира с одинаковой полученной
   телеметрией до поступления различающего сообщения. Текущий delayed route
   channel такой информационной изоляции всего агента не обеспечивает.
2. Многошаговая передача через цепочку ретрансляторов: выбор следующего узла,
   предотвращение циклов, сохранение исходного TTL и однозначного владельца,
   ограниченные приёмные буферы, повторные передачи без дублирования продукта.
3. Независимая периодическая выборка и transport model с потерями,
   переупорядочением и задержками подтверждений. Seed, очереди и приоритеты
   равных времён входят в checkpoint/replay контракт.
4. Масштабирование разнообразных заявок/геометрии с фиксированными split и
   сравнением политик при одинаковом бюджете. Публиковать все неуспехи,
   стоимость решений, память и долю доставки до SLA.

Для каждого блока: локальные тесты, воспроизводимое исследование,
installed-wheel smoke и scope/acceptance-запись. По текущему решению
пользователя CI и удалённые проверки не добавляются. Git commit/push
выполняет пользователь.

### Многошаговый профиль, 16 ноября 2026

[Multihop campaigns](MULTIHOP_CAMPAIGNS.md) реализует отдельную четырёхаппаратную
постановку с двумя ISL-переходами, объявленной продуктовой топологией и
строгим уменьшением hop-distance в базовой политике. Это начальное закрытие
пункта о многошаговой передаче, а не общий планировщик динамических сетей.
Остаются временные обходы, согласованная задержка всех наблюдений/ACK,
доказательства для изменяемого графа и измеренные большие группировки.

### Обход и восстановление радиолиний, 16 ноября 2026

[Detour campaigns](DETOUR_CAMPAIGNS.md) добавляет пятую платформу и длинный
обход недоступного звена. Базовая политика использует текущий централизованный
RF-граф, историю custody и ограниченный опрос для обнаружения восстановления.
Запрет повторного владельца допускает длинный обход без статического progress
gate. Остаются независимые периоды/задержки всех каналов, прогноз окон,
распределённое согласование и измеренные нагрузки больших группировок.

Для ускорения генерации корпусов: рассмотреть пакетный экспорт нескольких
форматов из одного подтверждённого replay, сохраняя привязку к исходникам,
окружению, исходной записи и единому результату проверки. Текущий экспорт
каждого формата повторно исполняет миссию; это корректно, но дорого на
длительном горизонте. Оптимизация требует отдельной проверки эквивалентности,
а не отключения replay или перепривязки старых записей.

### Орбитальные постановки, 16 ноября 2026

[Orbital maneuver missions](ORBITAL_MANEUVER_MISSIONS.md) добавляет семь
целей маневрирования и переиспользуемый `orbit_elements` goal: подъём/снижение,
круговизация, плоскость, апсиды и снижение перигея для утилизации.
Это центральные импульсные Earth-задачи с native топливом, а не новые модели
возмущений/атмосферы. Общее число каталожных рецептов —35.

Следующие блоки расширения именно моделирования: GEO/длительное удержание
с возмущениями и конечной тягой; телекоммуникационные потоки/QoS/handover;
научные наведения с накоплением экспозиции и ограничениями засветки;
многоэтапные inspection/abort и относительная навигация. Стыковка/заправка
требуют контактной динамики; атмосферный вход —собственной модели атмосферы,
аэродинамики и тепла. Не называть эти постановки реализованными по одному
названию сценария или критерия. Для каждого блока нужны исполнение,
отрицательные случаи, ресурсные балансы, аналитические/независимые проверки
и полная воспроизводимость исходных эпизодов.

### Конечная RTN-тяга, 16 ноября 2026

[RTN finite thrust](RTN_FINITE_THRUST_MISSIONS.md) добавляет пересчёт
локального базиса по текущему интегрируемому состоянию, пять задач
поперечной/радиальной/нормальной тяги и проверку ориентации эллипса
по вектору эксцентриситета. Каталог —40 рецептов. Это идеальное наведение,
не BODY/ADCS-модель. RTN covariance/EKF явно не поддержаны до реализации
state-dependent Jacobian. Далее нужны наведение с реальной ориентацией
и ограничениями, вариационная модель/сенсорное управление, затем
многоэтапные/длительные задачи с согласованным бюджетом ошибок и ресурсов.

### RTN: ковариация и оценивание, 16 ноября 2026

[RTN uncertainty](RTN_UNCERTAINTY.md) добавляет аналитическую производную
state-following направления по шести координатам, STM/native P и opt-in
`rtn_finite_burn` EKF. Jacobian/STM проверяются возмущёнными расчётами;
примерные миссии доставки дают noisy/delayed/dropout наблюдения отдельно
от trainer-only ошибок. Это не снятие запрета truth-based orbital goals
для сенсорных task-проекций. Далее нужны безопасные орбитальные цели для
оценочного управления, uncertainty по массе/исполнению/наведению и
Monte Carlo-исследования NIS/NEES/coverage. Не трактовать положительную
полуопределённость P или один удачный seed как полётную калибровку.

### Ошибки исполнения конечной тяги, 16 ноября 2026

[Finite-burn execution errors](FINITE_BURN_EXECUTION_ERRORS.md): разделены
командные и фактические сила, Isp и направление. Поддержаны постоянные
ошибки GCRS/RTN-команд, фактический расход и пределы, отмена и checkpoint;
сенсорный EKF продолжает использовать номинальную команду. Десять сценариев
сохраняют replayable RL и номинальную SFT-демонстрацию доставки. Не добавлять
их к числу уникальных физических постановок каталога: это варианты одного
процесса доставки. Не заявлять по ним адаптивное управление или калибровку.
Далее: безопасные орбитальные цели на оценках, оценивание bias/массы,
много-seed consistency/coverage, ограничения ориентации и переходные
процессы двигателя. Постоянный перекос в RTN не заменяет rigid-body ADCS.

### Орбитальное управление по оценке состояния, 16 ноября 2026

[Estimated orbital control](ESTIMATED_ORBIT_CONTROL.md): отдельный opt-in
контракт кампании допускает абсолютные орбитальные цели только у оценщика
в фиксированный конечный момент. Прямые sensor-task physical residuals
по-прежнему запрещены. Публичная pulse-политика выбирает ±RTN-команды
по EKF и объявленной цели; данные сравнивают feedback с open-loop,
ожиданием, обратной тягой и blackout. Это локальная 100-секундная задача
при центральной гравитации и фиксированных ошибках, не полная миссия
с ограничениями безопасности. Далее нужны новые геометрии/временные
масштабы, held-out splits, engine-bias/масса в оценщике, constrained guidance,
ориентация и независимые физические эталоны. Не выдавать три seeds одного
смещения за статистическую гарантию или внешний промышленный benchmark.

### Бюджеты и дискретный радиальный коридор, 16 ноября 2026

[Constrained orbital control](CONSTRAINED_ORBIT_CONTROL.md): публичное
резервирование полного командного импульса, отсев по инженерной границе
расхода и приближённым навигационным/двигательным запасам; у оценщика —
фактический расход и радиус на сетке, влияющие на терминальный успех
и отдельный штраф за нарушения. Парные сценарии отличают недостижение
цели без нарушения от достижения координат ценой нарушения. Runtime
не является аппаратным interlock по этим ограничениям. Далее нужны
непрерывное оценивание траектории, корректная uncertainty propagation,
constrained guidance с actuator states и независимая аппаратная валидация.

### Радиальная огибающая интерполянта, 16 ноября 2026

[Radial interpolant envelopes](RADIAL_INTERPOLANT_ENVELOPE.md): opt-in
терминальный расчёт границ радиуса внутри сохранённых кубических дуг,
интервальные коэффициенты Бернштейна, корректное обрезание неисполненных
прогнозов и явное unresolved при недостаточных доказательствах.
Контрпример показывает пропуск пика сеткой и исключается из обучающих
выгрузок при ложноположительном sampled-исходе. Это огибающая native
интерполянта, не независимая непрерывная граница физической траектории.
Далее: оценки погрешности интеграции/интерполяции, uncertainty propagation,
относительные траектории/keepout и независимая физическая валидация.

### Попарная дистанция и сенсорное избегание сближения, 16 ноября 2026

[Relative interpolant keepout](RELATIVE_INTERPOLANT_KEEPOUT.md): общая
разбивка независимых дуг, интервальная разность GCRS-кубиков, terminal-only
keepout с отдельным штрафом и unresolved без ложного успеха. Примеры
соединяют независимый полёт двух аппаратов, шумные/задержанные оценки
и ранний манёвр одного из них. Это геометрия сохранённых интерполянтов,
не вероятность столкновения и не непрерывная физическая гарантия.
Глобальный пункт continuous_relative_safety не считать закрытым: нужны
границы физических ошибок и joint uncertainty. Далее — cross-covariance,
constrained encounter planning, несколько активных аппаратов и независимые
реальные encounter distributions. Число поддерживаемых task-сенсоров
по-прежнему ограничено восемью; масштабирование на тысячи не проверено.

### Совместная оценка Cartesian-ошибок, 18 ноября 2026

[Joint Cartesian navigation](JOINT_CARTESIAN_NAVIGATION.md): отдельное
сериализуемое ядро двух аппаратов сохраняет cross-covariance при прогнозе
разными STM, общем аддитивном шуме и абсолютных/относительных измерениях.
Миссии keepout используют консервативную границу `2(Pa+Pb)`, если корреляция
неизвестна; не приравнивают сумму marginal P к совместной оценке.
1 536 matched-linear/Gaussian попыток и новый replayable корпус keepout
подтверждают ограниченный контракт, не реальную вероятность столкновения.
Это **не** автоматический joint EKF поверх существующей native очереди:
следом нужны packet identity, причинный replay задержанных измерений,
управляемые номинальные дуги/STM, нелинейные consistency-исследования и
кооперативное управление несколькими активными аппаратами. Глобальный
`continuous_relative_safety` по-прежнему открыт; каталог остаётся 40 рецептов.

### Причинный joint replay поверх native-сенсоров, 18 ноября 2026

[Joint navigation packet replay](JOINT_NAVIGATION_PACKET_REPLAY.md):
packet identity, bounded acquisition-order replay, delayed delivery, notices
о drops и source-bound checkpoints; новая coasting-обёртка обрабатывает raw
пакеты двух native-датчиков без повторного слияния их EKF posteriors.
Атомарность распространяется на native-session и joint-stream; дубли запросов
не меняют P. 182 локальных теста и три replay-серии, installed-wheel smoke.
Это центральный пассивный режим, не controlled CampaignSession. Следом:
известные управляемые дуги/масса, causal replay команды и измерения на общей
эпохе, затем агентные решения по совместной P и новый SFT/RL-корпус.
Полный replay/cold copy ограничены бюджетами; их масштабирование ещё не измерено.

### Известные манёвры в совместном replay, 18 ноября 2026

[Controlled joint navigation](CONTROLLED_JOINT_NAVIGATION.md): команды
GCRS-импульсов и конечной GCRS/RTN-тяги, номинальная масса, ковариация
импульса, оба активных аппарата и сокращение интервала при отмене.
TaskSession экспортирует raw-доставленные пакеты и известную историю
команд, сохраняя время отмены. 247 тестов, пять native-серий и отдельный RK4;
installed wheel проверен вне checkout. Это явный central observer bridge:
task.step и joint.receive пока две транзакции, campaign joint-view и
агентная политика ещё не внедрены. Далее — их общий атомарный контракт,
совместное constrained guidance и native-оцениваемый SFT/RL-корпус.
P не включает uncertainty массы/исполнения; реальные physical bounds,
нелинейная consistency и внешняя аппаратная валидация остаются открытыми.

### Атомарный native/joint control, 18 ноября 2026

[Atomic joint task session](ATOMIC_JOINT_TASK_SESSION.md) закрывает общий
commit исполнения и совместной оценки для центрального двухаппаратного
режима. Подготовленные кандидаты публикуются вместе; исключение после
native-тяги, EKF или сериализации не меняет committed топливо/команды/время.
Один revision, идемпотентность конкурентных запросов, source/environment-bound
checkpoint и единственный joint view. 278 тестов, шесть native-серий,
rollback witness и installed-wheel smoke. Это TaskSession, не CampaignSession:
goals, агентная guidance-политика и SFT/RL-корпус остаются следующим блоком.
Cold replay ограничен 128 решениями; быстрый fork и долгие миссии требуют
отдельной проверки. Physically calibrated uncertainty/Pc не заявляются.

### Atomic joint endpoint campaign и обучающие эпизоды, 20 ноября 2026

[Joint campaign training](JOINT_CAMPAIGN_TRAINING.md) связывает атомарный
native/joint commit с однофазным trainer-only endpoint scoring, топливом,
радиальным коридором и pair keepout. Интегрированы IndustrialEpisode,
restore и verified SFT/RL export через `joint_campaign` JSON tool adapter.
321 локальный тест, восемь replay-эпизодов, 8 RL / 4 SFT строк;
проверены также неуспехи и границы dataset eligibility. Teacher следует
публичному расписанию, не выполняет closed-loop guidance или оптимизацию.
Далее — политика по joint P с перепланированием, разнообразные геометрии
и длительности/held-out splits, два активных аппарата и реальные consistency
исследования. Multi-phase сенсорные кампании, perturbations/ADCS uncertainty,
быстрый fork и физически подтверждённые safety/Pc остаются открытыми.

### Public joint feedback guidance, 20 ноября 2026

[Joint feedback guidance](JOINT_FEEDBACK_GUIDANCE.md): на каждом idle pulse
boundary пересчитывается nonlinear nominal прогноз обоих аппаратов и полной
joint P для coast/finite-burn кандидатов. Используются cross-covariance,
командные резервы, fuel bound и sampled radius/keepout margins. Кандидат
с исчерпанным топливом/ошибкой prediction отклоняется отдельно; базовый
неприменимый coast не маскируется. 341 тест, парные feedback/open-loop/
blackout сравнения, 8 RL / 3 SFT строк. При thrust 70%/130% без задержки
цель достигнута с 6/3 pulses вместо номинальных 4; delayed-underpowered
случай остался неуспешным и сохранён. Это scripted rolling baseline,
не обученная/оптимальная guidance и не safety certificate.
Следом — engine/mass bias и latency-aware guidance, более длинные планы
с активными burns/cancel, held-out геометрии/много seeds и два управляемых
актора в одном поиске. Cold replay, physical error bounds/Pc и внешняя
аппаратная валидация по-прежнему не закрыты.

### Оценивание effective execution gain, 20 ноября 2026

[Execution gain estimation](EXECUTION_GAIN_ESTIMATION.md): opt-in 14-state
joint RV/log-gain EKF, RV/η cross-covariance, Joseph updates и повтор полного
известного command/packet пути при задержках. Gain-aware forecast сохраняет
P14, не обнуляет correlations и не ослабляет fuel/command guards. Масса/Isp
остаются номинальными; estimated κ — коэффициент ускорения, не отдельная
flight-калибровка thrust/mass. 358 тестов, шесть paired episodes, 6 RL / 3 SFT
строк. Delayed 70%/130% случаи достигли цели, nominal-filter/blackout
контроли и tight-budget неуспехи сохранены. Пассивный B не получил ложного
gain confidence. Далее — multi-seed consistency/misspecified priors,
directional/time-varying errors и observability, оба активных актора,
длинные планы и быстрый fork. Physical safety/Pc и аппаратная валидация открыты.

### Нелинейная consistency execution EKF, 20 ноября 2026

[Execution estimator consistency](EXECUTION_ESTIMATOR_CONSISTENCY.md):
128 paired seeds × 6 профилей, два активных RTN-аппарата, независимый RK4
reference, terminal joint/relative/gain NEES и NIS, Wilson coverage intervals,
сохранение всех attempts и точный повтор отчёта. Проверяются неправильный
prior, недооценённый R, направление тяги, blackout и не возбуждённый gain B.
Все 768 попыток вычислены; результаты выявили недостаточную калибровку,
а не закрыли её: matched gain coverage 87,5% при nominal 95%, blackout
joint coverage 64,1%. Даже приемлемый последний NIS не исключает biased belief.
Далее — nonlinear ensemble/cubature propagation с независимой проверкой,
observable direction-error model, больше геометрий/длительностей и
held-out исследования. Confidence, physical safety/Pc и flight calibration
по-прежнему открыты; новых RL/SFT samples или LLM training здесь нет.

### Cubature prediction для joint исполнения, 20 ноября 2026

[Cubature execution prediction](EXECUTION_CUBATURE_PREDICTION.md): opt-in
28-point spherical-radial nonlinear propagation, PSD/singular covariance
roots без jitter, 14-state cross-covariance, dense-output invariance,
replay/cancellation/checkpoint и integration с atomic campaign/guidance.
Default EKF сохранён; cubature явно требует zero continuous process PSD.
Independent Gauss–Hermite/RK4 проверка и 768 paired diagnostic attempts
на новых seeds 128–191. Matched gain coverage 84,4% → 96,9%; blackout
joint 62,5% → 87,5%. Это частичное улучшение, не calibration certificate:
direction/R mismatch остаются с нулевым joint coverage, biased prior
и Gaussian projection всё ещё проблемны. Следом — непрерывный stochastic
Q, наблюдаемая direction-error model, разные геометрии/длительности,
multi-actor guidance и быстрые forks. Physical safety/Pc и flight data
validation остаются открытыми. Новых SFT/RL exports здесь нет.

### Mission Workbench: общий путь миссии, 20 ноября 2026

[Mission Workbench](MISSION_WORKBENCH.md) связывает существующие five-spacecraft
EO/processing/native RF/custody кампании с единым Python/CLI/API запуском,
live UI и replay-verified dataset bundles. Четыре варианта одной
конструктивной геометрии: direct, detour, recovery, blocked; wait control
сохраняет неуспех. UI показывает только текущие заявки, ресурсы и custody,
реальные команды и итог; trainer record скачивается отдельно. Публичная
эвристика не читает future configuration и не объявляется LLM.
Workflow не добавляет свободное назначение исполнителей или произвольные
новые миссии. Следом — общий редактируемый mission spec/capability contracts,
свободное назначение камер и relays, reprioritization/cancellation в одном
planner, persistent sessions, разные геометрии и реальный LLM benchmark.
Физическая калибровка и uncertainty/safety validation остаются отдельными
от native mission success требованиями.

### Свободное назначение допустимых камер в Workbench, 20 ноября 2026

[Mission allocation](MISSION_ALLOCATION.md): существующие unallocated-choice
native задачи и bounded joint-action planner связаны с Workbench. Три камеры,
два шлюза, шесть заявок в двух волнах, native owner и локальный raw-продукт,
совместные commands с request/job/receiver exclusion. Public planning bridge
фильтрует невыпущенные request/action IDs; подтверждённые назначения видны
в UI/API и timeline. EO-профили остаются с заданными A/B; новые allocation,
fault, restricted и blocked — условия одной синтетической геометрии, не
промышленная независимая калибровка. Далее: пользовательские capability
contracts, cancellation/reprioritization, recovery/reacquisition вместо
перемещения pinned workspace, compact LLM observations и более быстрый
verified export, разные геометрии и реальный LLM benchmark.

### Открытые геоданные и provenance, 20 ноября 2026

[Open geodata](OPEN_GEODATA.md): offline RFC7946 Polygon/MultiPolygon → native
AreaOfInterest с holes, проверкой multipart topology, WGS84/антимеридианом,
бюджетами, canonical input hash и source/ODbL/attribution notices. Тестируется
прямое использование импортированной области existing coverage kernel.
OSM допускает коммерческое использование при соблюдении ODbL; публичные
тайлы не используются для bulk training generation. Фактические OSM
экстракты не скачивались: тесты и smoke явно synthetic. Далее — semantic
targets → пользовательские заявки/орбиты, AOI UI с атрибуцией и перенос
лицензионной lineage через datasets. Import сам по себе не подтверждает
права, не генерирует EO imagery и не делает реальную цель выполнимой.

### Географические заявки и source-aware datasets, 20 ноября 2026

[Geographic missions](GEOGRAPHIC_MISSIONS.md): локальный GeoJSON + source +
пользовательские assets + ограниченный mission contract компилируются в
native acquisition/processing/delivery. Орбиты и оборудование не перемещаются
ради успеха; representative point внутри AOI не заменяет whole-area coverage.
Public allocation teacher, compile replay, native episode replay и source
notices в SFT/RL/sidecar связывают импорт с обучающими данными. Синтетические
negative controls отделяют невозможное покрытие от sampling-budget ошибок.
Далее: импорт case и geographic AOI в UI/API, публичные orbit/date datasets,
tiling/mosaic/revisit, независимые geometry проверки и held-out LLM benchmark.

### Geographic Workbench, 23 ноября 2026

[UI/API](GEOGRAPHIC_WORKBENCH.md) принимают case или четыре geographic inputs,
заново проверяют компиляцию, отображают native metre/LAEA AOI с holes,
площадью, target, масштабом и атрибуцией. Будущие regions скрыты до release.
Terminal training download выполняет native replay, сохраняет data_sources,
неуспешные исходы не становятся SFT. Browser upload сохраняет JSON float
tokens для исходных seals. Карта без tiles/imagery/terrain; цвет — статус,
не покрытие. Далее: achieved footprint/coverage view с явной causality,
публичные орбиты/даты и tiling/revisit, geometry tool для LLM и независимый
benchmark; distributed/persistent service остаётся отдельным продуктовым блоком.

### Публичное полученное покрытие, 23 ноября 2026

[Coverage](PUBLIC_COVERAGE.md) связывает native area evidence с observations
агента, UI acquired/delivered слоями, timeline/report и verified SFT/RL.
Только materialized продукты и destination ACK; public local views без
trainer truth, future ID/geometry leakage или повторного суммирования
raw/processed/relayed lineage. История discarded/consumed не равна inventory.
Coverage opt-in для legacy кампаний и включён для geographic workflows.
Далее отдельные крупные блоки: mosaics/tiling и reacquisition непокрытого
остатка; revisit и deadlines на разных публичных orbit/date геометриях;
quality-aware usable coverage; bounded geometry tools/compact LLM contexts;
независимые comparisons и реальные learned-policy benchmarks. Настоящая
распределённая задержанная телеметрия остаётся отдельной моделью.

### Geographic mosaics, 23 ноября 2026

[Мозаики](GEOGRAPHIC_MOSAICS.md): bounded clipped LAEA grid → несколько
native captures → общий multi-input processing DAG → shared final delivery.
Исходный parent AOI и min_fraction сохраняются; hardware/orbits не двигаются.
Одна камера обеспечивает locality raw inputs; общая память/workspace,
дедлайн, pointing, RF и ACK проверяются native. Public coverage.groups и
геометрический остаток доступны агенту, карте и verified SFT/RL.
Контроль одной съёмки сохраняет неуспех, не получает credit за число tiles.
Это не stitching изображений. Далее: adaptive gap targets с безопасным
изменением DAG, revisit на длительных публичных orbit/date профилях,
quality-aware остаток и отдельная модель распределённой raw fusion.

### Bounded adaptive gap coverage, 23 ноября 2026

[Adaptive controller](GEOGRAPHIC_ADAPTIVE.md): online request/job creation
через native request_added на текущем runtime; исходные products, clock,
resource ledgers и completed lineage сохраняются. Proposals используют
current acquired/delivered remainder и объявленный candidate bank; parent
95% требует destination ACK, независимо от patch acceptance. Native fork
охватывает injection, execution, advance и projection до commit; replay
восстанавливает динамический граф. Workbench/API, parent counters и verified
SFT/RL подключены. Это отдельная постановка, не скрытая замена fixed mosaic
criteria. Далее: безопасное создание новых target coordinates с полным
checkpoint/rollback для dynamic geometry; quality-aware parent residual;
длинные окна/revisit и реальные публичные геометрии; distributed raw fusion,
compact observation/token budgets и сравнения learned planners.

### Compact public agent transport, 23 ноября 2026

[Компактный transport](COMPACT_AGENT_TRANSPORT.md) реализован для native
campaign и adaptive coverage: opt-in byte caps, явно частичные summaries,
revision/hash-bound read tool с отдельным бюджетом, нулевой native advance
при чтении, полный public audit trace вне training messages. API отделяет
model-facing ответы от полной операторской карты; provenance/retry/replay и
SFT/RL export сохраняются. Парный synthetic geographic контроль дал −47,37%
message bytes при одинаковых final checkpoint, метриках и timeline; teacher
видел полный публичный view в обеих ветках. 25 новых тестов и реальный browser
import/download/replay; wheel-проверка adaptive prefix, не full mission claim.
Далее: tokenizer/context-aware budgets и learned detail selection; по физике
quality-aware usable coverage, revisit и distributed fusion. Компактный
transport сам по себе не является новым доказательством физической точности.

### Usable coverage and quality-aware recovery, 23 ноября 2026

[Пригодное покрытие](USABLE_COVERAGE.md): explicit optical/SAR quality в
geographic spec проходит до native child requests, mosaic union и adaptive
parent objective. Геометрия сохраняется отдельно от spatial quality-filtered
acquired/delivered layers; destination ACK обязателен. Unknown/cloud не дают
credit, evidence immutable, lineage/hash/time проверяются. Adaptive proposals
используют пригодный остаток; rollback охватывает quality projection.
Workbench показывает обе метрики и переключает геометрические/пригодные слои;
compact transport, replay и SFT/RL используют те же публичные данные.
Сериализация spec без quality сохраняет прежние v1 case seals/IDs.
Далее: длительные revisit и bounded повтор целей во времени, стоимость
пересъёмки, forecast uncertainty, независимая физическая валидация. Текущая
модель остаётся sampled surrogate на объявленных masks/sensor assumptions.

### Temporal monitoring windows, 24 ноября 2026

[Revisit](TEMPORAL_REVISIT.md): opt-in публичное расписание 2–8 окон,
bounded reuse целей, пауза после materialized acquisition и freshness cutoff
на deadline окна. Native request/job/raw/final IDs новые; ресурсы, clock и
исходные орбиты общие. Window ACK union считает только новые цепочки этого
окна; settlement включён в atomic fork/witness/replay. Без pending commands
и requests доступны native idle advances с clipping на публичных границах.
Workbench/API, compact/full training и window report/timeline подключены.
Deadline может быть до native ceiling 259200 с, но это не квалификация
многосуточной миссии: текущие controls короткие плюс 300-секундный coast.
Далее: настоящие multi-orbit passes и независимые access/pointing comparisons,
стоимость/приоритет мониторинга, rolling freshness и distributed products.

### Central adaptive fleet monitoring, 24 ноября 2026

[Adaptive fleet](ADAPTIVE_FLEET.md): opt-in 2–4 объявленные камеры, явный
request_actor, singleton native eligibility, резерв отдельно от admission.
Совместные intents исполняются на одних часах; текущие ground bookings,
активные downlinks и terminal cap ограничивают admission. Новые цепочки
после отказа сохраняют старые продукты; общий parent union считает
доставленные footprints разных владельцев без raw migration.
Revisit/quality/compact transport, атомарный fault cursor и UI/API подключены.
Будущий отказ не раскрывается ни контрактом, ни публичной длительностью wait.
Квалификация: 231 тест (5 прежних медленных исключены), native studies с
удержанными failures, browser, offline wheel и cold readback; точные outcomes
и хеши находятся в acceptance receipt. Далее: multi-orbit independent access,
product-aware ISL/ground planning, delayed distributed observations,
benchmark приоритетов/стоимости. Central ideal-current dispatcher не закрывает
эти блоки и не доказывает flight calibration или превосходство конкурентов.

Перед расширением длительности тяжёлых fleet controls нужен отдельный профиль
стоимости исполнения, export и replay на фиксированном оборудовании. Прогон
кооперативной миссии с широкой геометрией занимает минуты; сокращение tool calls
само по себе не квалифицирует latency или масштабирование физического ядра.
Оптимизации fork/checkpoint/проекций должны подтверждаться теми же физическими
метриками и независимым replay, без отключения проверок достоверности.


### Sampled event waiting, 26 ноября 2026

[Event wait](EVENT_WAIT.md): opt-in wait_for_event объединяет пустые решения
агента; native физика продолжает выполняться не реже обычного control tick.
Публичные goal boundaries, применённые private events, дискретные изменения
текущего состояния, timeout и poll cap возвращают управление. Один atomic fork
сохраняет rollback всех внутренних шагов. Фактическое время, stop reason и polls
проходят через compact transport, Workbench report и native-replayed SFT/RL.
Короткие парные thermal controls сравнивают полные metrics и управляющий schedule.
Это не continuous event detector, физический fast-forward или квалификация
многосуточной группировки. Следующие блоки: независимая multi-orbit qualification,
product-aware ISL/ground planning, delayed distributed observations и LLM benchmark.


### Shared public projection reads, 27 ноября 2026

[Public read reuse](SHARED_PUBLIC_READS.md): один временный `_ProjectionReads`
на adaptive `_view`, включая catalogue, coverage, fleet readiness, pointing,
planning и thermal. Между native mutations и event polls контекст не сохраняется.
Без изменений интегратора, физического sampling или полноты аудита. Парные
uncached/shared controls проверяют полные transitions, metrics и native witness.
Uncached — абляция, не точная предыдущая версия; первый профиль старой версии
сохранён отдельно. Далее: профиль поздних стадий с большим quality evidence,
раздельные benchmarks export/replay, распределения latency на фиксированном
оборудовании и multi-orbit scaling. Этот подэтап не закрывает остальные типы
сессий, distributed control или аппаратную квалификацию.


### Quality evidence lineage projection, 27 ноября 2026

[Quality lineage](QUALITY_LINEAGE_PROJECTION.md): общая проверка конфликтов и
бюджета без ненужного создания owned copies, полные hash-проверки каждой копии и повторное использование geometry reads
для совпадающих evidence и повторное использование идентичного product clipping
внутри одного usable_summary. Per-product source/actor/time/AOI проверки остаются;
публичный merge_evidence сохраняет owned output. Native clear/clearing records
сравниваются с исходным алгоритмом; cloud/poor-gsd failures остаются в контролях.
Далее: отдельно профилировать native snapshot/audit и sensor evidence, измерять
end-to-end export/replay на насыщенных длительных миссиях. Полный replay не
отключается, аппаратная точность и throughput группировки этим не квалифицируются.


### Bundle preflight and postflight, 27 ноября 2026

[Bundle integrity](BUNDLE_PREFLIGHT.md): verify_mission проверяет разрешённые
имена и типы файлов, строгий UTF-8 JSON, digests и episode seal до native replay.
Полностью resealed подделки по-прежнему проходят полный replay и сравнение
derived results. Canonical JSON сравнение не смешивает bool/int/float; точные
байты training rows проверяются как раньше. После replay повторно проверяются
файлы и manifest по raw SHA-256, включая изменения форматирования. Writer v1
не менялся. Далее: отдельно измерить память/throughput больших bundles,
ограничить недоверенные загрузки на уровне worker и профилировать native
snapshot/sensor costs; preflight не заменяет replay или изоляцию файловой системы.

### Bundle resource admission, 2 декабря 2026

[Лимиты чтения](BUNDLE_RESOURCE_LIMITS.md): строгий неизменяемый BundleReadLimits,
отдельные байтовые бюджеты manifest/файла/набора, проверка всего inventory до
крупных документов, ограниченное чтение с учётом фактических байтов и проверка
вложенности до JSON decoder. Те же бюджеты действуют после native replay;
второй проход освобождает документы по одному, RL/SFT не удерживаются в первом.
API и CLI позволяют явно задать политику допуска без отключения replay.
Это не RSS/CPU sandbox и не streaming parser. Следующие самостоятельные этапы:
worker wall-time/cancellation, streaming/архивные лимиты, qualification крупных
миссий и профиль snapshot/sensor costs; физические модели этим не расширены.

### Isolated bundle verification, 4 декабря 2026

[Worker](BUNDLE_VERIFICATION_WORKER.md): полный verify_mission в свежем interpreter,
монотонный wall-time deadline, threading.Event cancellation, ограниченный ответ
с nonce, cleanup/reap при завершении и ошибках. POSIX worker владеет отдельной
группой процессов; Windows ограничен direct child. CLI opt-in --timeout-sec
сохраняет синхронный путь по умолчанию. Native replay и read limits не обходятся.
Далее: admission/concurrency и progress, независимая квалификация длительных
миссий, RSS/CPU supervision и профиль snapshot/sensor costs. Этот этап не
добавляет физические модели, sandbox или distributed scheduler.

### Phased fleet and stage profiling, 4 декабря 2026

[Phased fleet](PHASED_FLEET_PROFILING.md): готовность preloaded metadata products
в нескольких эпохах, отдельные deadlines и один непрерывный runtime без reset
ресурсов. Опциональный cProfile по меткам execution/fork/checkpoint/replay/export
сохраняет native gates, bounded top output и отключается при ошибке. Проверяются
direct/fresh-process continuation и instrumented physical/trace parity.
Это fixed-ephemeris synthetic workload, не новые EO acquisitions или подтверждение
всех сочетаний fleet/horizon. Следующие самостоятельные блоки: независимые
multi-orbit service sweeps, насыщенные EO/CPU/ISL, delayed distributed control,
RSS supervision и независимая аппаратная квалификация. Общий план не завершён.

### Owned snapshot copies, 4 декабря 2026

[Snapshot ownership](SNAPSHOT_OWNED_COPY.md): существующий owned_copy применён
к fork control-plane graph с общим definition memo и capture точного
ReferenceDownlinkMission. Subclasses остаются на standard deepcopy; dynamic
capture и интегратор не менялись. Проверяются alias/cycle/array ownership,
rollback и old-algorithm versus current physical/trace/replay parity.
Нет immutable sharing, cross-call cache или новых флагов обхода проверки.
Далее: повторяемые latency distributions, dynamic/coupled snapshots, насыщенные
EO/CPU/ISL и независимая физическая квалификация; общий промышленный план открыт.

### C01-A optical tasking benchmark, 4 декабря 2026

[C01-A](TASKING_BENCHMARK_C01.md): frozen plain geographic optical cases,
общие public observations для policy callbacks, полный native save/readback replay,
per-order usable delivery и реальные native latency timestamps. Callback errors,
непоступившие заявки, rejected actions и native/tool budget outcomes не исчезают
из знаменателя. Первый synthetic профиль охватывает clear/cloud/poor-GSD/
station-outage/competition. C01-B (client/fixed baseline, multi-camera, dynamic
orders/replanning) и C02 (договорные tariffs и экономический ledger) открыты.

### C01-B1 fixed schedule and continuation, 4 декабря 2026

[C01-B1](TASKING_SCHEDULE_C01_B1.md): фиксированный внешний план, explicit
двухкамерная synthetic сцена, cold resume_episode через полный prefix replay,
сохранение IDs/messages/budgets и exact direct/continued records при работающей
CPU. Callback-state continuation и restart отдельного процесса не заявляются.
Открытый C01-B2 требует общей интеграции новых/отменяемых заявок в geographic
compiler, lineage, goals и business denominator; отдельные demand helpers не
объявляются автоматически частью C01. C02 и C04 остаются открытыми.

### C02-A contract scenarios, 7 декабря 2026

[C02-A](TASKING_ECONOMICS_C02_A.md): replay-bound evaluator ledger для delivery
fees, deadline service credits и optional surrogate energy charge. Полные order
denominators, pending deadlines, неизвестные цены и all-actor consumption
обрабатываются отдельно. 51 local test, четыре synthetic schedule controls,
exact direct/continued ledger parity и отдельный installed-wheel positive replay.
Это часть C02: ground/CPU billing, dynamic geographic orders, client baseline,
реальные тарифы/телеметрия и коммерческая валидация остаются открытыми.
