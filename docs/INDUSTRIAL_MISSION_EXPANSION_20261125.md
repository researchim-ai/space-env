# Расширение промышленных миссий и доказательство качества

Дата анализа: 25 ноября 2026. Это план разработки, не перечень уже закрытых
возможностей. Коммерческие приоритеты ниже — инженерная гипотеза, которую
нужно проверять интервью с операторами и пилотными задачами. Наличие миссии
у NASA/ESA подтверждает практическое применение, но не спрос на нашу библиотеку.

## Проверенная исходная точка

Прочитаны `industrial/missions.py`, `tasks/catalog.py`, `industrial/fleet.py`,
`industrial/adaptive_coverage.py`, `industrial/native_service.py`,
`mission/sar_ops.py`, `envs/conjunction_env.py`, `scaling/full_orbit.py`,
`core/space_weather.py` и документация последних geographic/fleet этапов.
Это целевой аудит направлений расширения, не новый построчный аудит всех модулей.

Текущий вызов `mission_families()` возвращает 5 семейств и 51 стартовый профиль:
EO — 3, communications — 7, proximity — 5, faults — 3, orbit/deployment — 33.
Профили включают negative cases и train/development/test варианты; **51 не
означает 51 физически разную миссию**. Geographic adaptive/fleet workflow
существует отдельно, поэтому этот discovery не описывает всю библиотеку.

Уже есть native съёмка/обработка/ISL/ground custody, орбитальные манёвры,
навигационные модели, относительное движение и fault-management постановки.
У нового adaptive workflow есть геометрическое/пригодное покрытие, revisit,
центральное назначение 2–4 камер, совместные команды, fault takeover,
Workbench, causal observations и replay-verified SFT/RL. Его qualification
описана в [ADAPTIVE_FLEET.md](ADAPTIVE_FLEET.md).

Главные границы: эти исполнители не полностью взаимозаменяемы; adaptive fleet
пока без gateways/ISL и delayed distributed telemetry; короткие controls не
доказывают многовитковую работу; positional inspection не является визуальной
инспекцией или стыковкой; SAR resource surrogate не является генератором raw
радара. Имеющиеся full-orbit, navigation и weather модули надо переиспользовать,
а не объявлять отсутствующими или переписывать параллельно.

## Пакет A — полноценная операционная миссия

### A1. Многовитковый мониторинг и SLA

Обновление 26 ноября: реализован первый подэтап — opt-in nominal access
calendar для adaptive/revisit, bounded root searches, compact observations,
Workbench и независимые circular-orbit comparisons. Одновременно устранено
лишнее копирование RF history/материализация отчётов во внутренних ticks,
с parity и rollback tests. Границы и qualification:
[ACCESS_CALENDAR_AND_MULTIORBIT.md](ACCESS_CALENDAR_AND_MULTIORBIT.md).
Весь A1 этим не закрыт: multi-station objective, LEO/SSO ensemble, полноценные
24–72 ч execution, SLA/стоимостные comparisons и независимые frame references
остаются обязательными отдельными подэтапами.

Qualification feedback: исходный short-scene thermal hardware выполнил
первое окно, но затем вошёл в safe mode и провалил второе. Отдельный
preflight radiator variant в native исполнении выполнил три окна за
12493.77571 с; менялись только emission area и hull–radiator conductance.
Это synthetic hot-limit control: унаследованные cold limits 1/2 K не
позволяют заявлять пригодность реальной электроники. Следующий подэтап A1
должен включать cold/hot operating ranges, heaters с native power accounting,
безопасные coast attitudes, event-driven waiting и быстрый persistent restart.

Следующее дополнение A1: [THERMAL_CONTROL.md](THERMAL_CONTROL.md) подключает
native node temperatures, явные cold/hot limits, paid thermostats и guarded
recovery к adaptive observations/API/Workbench и SFT/RL. Шесть коротких
synthetic controls дают два успеха и четыре неуспеха; пик питания и SOC
влияют на нагрев и длительность миссии. Это bridge/qualification stage,
не реальные аппаратные диапазоны или суточная thermal qualification.

Пользователь: оператор EO, поставщик мониторинга инфраструктуры/агро/моря.
Агент выбирает аппарат, виток, участок и станцию, выдерживает свежесть,
сроки и приоритеты заявок; отказывается от невыполнимого с явной причиной.

Реализовать календарь access intervals с уточнением границ, release/deadline,
произвольную эпоху, несколько станций, eclipse/charge/thermal cycles,
возобновление после checkpoint и сохранение частичного результата. Связать
существующий full-orbit compiler с adaptive/fleet, не создавать второй clock.
Forecast должен отличаться от truth; поздние обновления поступают причинно.

Метрики: доля SLA, возраст доставленных данных, p50/p95 задержки, стоимость
полезного покрытия, incomplete/expired requests, CPU/RAM и скорость исполнения.
Приёмка: разные LEO/SSO геометрии и станции, сценарии на 24–72 ч как целевой
бюджет qualification, eclipse recovery, недоступный виток, checkpoint посреди
сеанса; независимые access/trajectory сравнения с объявленными допусками.
Целевой горизонт не считать поддержанным до измерений времени и памяти.

### A2. Общий план съёмки, CPU, ISL и наземной доставки

Пользователь: оператор группировки и наземной сети. Агент решает не только
«кто снимает», но и где обрабатывать, какой продукт передавать, по какому
маршруту и когда резервировать терминал.

Подключить существующие native routing/custody/ACK к adaptive chains.
Начать с передачи готового final product. Только следующим этапом разрешать
raw transfer и удалённый processing DAG с проверкой доступности каждого
входа. Дедупликация, TTL, частичная передача, отмена и backpressure обязательны.
Нельзя удалённо запустить job, чьи входы не материализованы у исполнителя.

Приёмка: camera → gateway → ground, outage в середине передачи, alternate
route, конкуренция двух клиентов, отсутствие повторного кредита за копии,
отсутствие double-spend памяти/энергии; все outcomes native и replayed.

### A3. Экстренная заявка и восстановление плана

Пользователь: службы реагирования, EO-провайдер. Пожар, затопление, разлив
нефти или авария создают новую заявку; агент прерывает менее важную работу,
перепланирует и доставляет пригодный продукт до срока.

Добавить согласованный streaming demand/change/cancel к adaptive/fleet,
опираясь на существующий event driver. Сохранить продукт, уже собранный до
отмены, и явно определить его дальнейшее использование/оплату. Observation
получает alert только в момент доставки сообщения, не из hidden config.

Метрики: alert-to-action/alert-to-ACK, выполненная ценность заявок, штрафы
вытеснения и число необоснованных отмен. Позитивные и объективно невозможные
сценарии обязательны. Это оперативная симуляция реагирования, не автоматическая
физическая симуляция распространения пожара/наводнения.

### A4. Бортовая обработка и выбор объёма данных

Агент выбирает raw/crop/compressed/derived alert, место и качество обработки,
балансирует latency, energy, memory и полезность. Уровни качества/размера,
вычислительные затраты, ошибки классификации и calibration задаются явно.
Сначала использовать проверяемый declared surrogate; затем отдельный адаптер
реальных изображений/моделей. Не выдавать условный confidence за измеренную
точность распознавания. Сравнивать с downlink-all и фиксированной компрессией.

Практический прецедент: ESA Φsat-2 выполняет onboard image selection,
compression и прикладной анализ:
[описание ESA](https://www.esa.int/articles/phsat-2-begins-science-phase-for-ai-earth-images).

## Пакет B — безопасность, доступность сервиса и управление группировкой

### B1. Уклонение с продолжением полезной миссии

Объединить текущие conjunction/Pc, covariance, navigation и maneuver kernels
с расписанием EO/communications. Поток CDM или явно эквивалентных synthetic
assessment messages, ревизии, stale data, время/стоимость решения, ошибку
исполнения и повторную оценку после манёвра задать в одном контракте.
Не считать Pc или уменьшение miss distance единственным сертификатом
безопасности; проверять validity assumptions и вторичные сближения.

Метрики: риск по объявленной модели, missed events, delta-v, lost service,
false alarms, время обработки. Эталон: независимая оценка trajectory/covariance,
известные тестовые случаи. Практический контекст:
[ESA CREAM](https://www.esa.int/articles/cream-avoiding-collisions-in-space-through-automation).

### B2. Удержание, развёртывание и замена аппарата

Расширить короткий phasing до многовитковых slot/ground-track задач:
station-keeping, differential drag при подходящем профиле, ввод резерва,
перестройка после отказа и сохранение coverage/service во время манёвров.
Для GEO отдельно определить longitude/inclination box, force model,
источники возмущений и длительный тест; не переносить LEO допуски автоматически.
Метрики: удержание слотов, service availability, fuel/lifetime trade-off.

### B3. Диагностика при неполной и запаздывающей телеметрии

Существующие ideal BIT/reset и current-health заменить opt-in наблюдением
симптомов: latency, dropout, noisy/stale sensors, неразличимые причины,
стоимость diagnostic actions. Скрытые labels только у scorer.
Агент учится диагностировать, проверять гипотезу, безопасно восстанавливать
систему или сохранять деградированный сервис. Нужны false reset, persistent
fault и ошибочная диагностика; метрики diagnosis/recovery time и lost service.

### B4. Распределённая автономность

Добавить local beliefs, доставляемые сообщения с byte/time/energy cost,
дублирование/потерю команд, task leases, conflicts и восстановление после
partition. Central teacher остаётся отдельным baseline. Actor observation
не должен бесплатно видеть актуальные состояния всей команды.
Измерять throughput, conflict/lost-task rate, связь и деградацию при partition.
Реальное направление подтверждает
[NASA Distributed Spacecraft Autonomy](https://www.nasa.gov/centers-and-facilities/ames/what-is-nasas-distributed-spacecraft-autonomy/).

## Пакет C — новые типы полезной нагрузки и сервисов

### C1. Согласованные optical + SAR + thermal задания

Поддержать выбор сенсора и парные/многократные измерения с временным разносом,
условиями света/погоды и разной полезностью результата. Multi-sensor acceptance
не равен «любой одиночный снимок». Сначала task/quality surrogate, затем
валидация доступности/качества на открытых данных. Это полезно для реагирования
и мониторинга, но не создаёт автоматически достоверные synthetic images.

### C2. InSAR и стереосъёмка

Агент планирует совместимую пару/серию: geometry, incidence, baseline,
temporal separation, orbit knowledge, storage и согласованную доставку.
Физическая генерация фазового SAR/DEM — отдельный fidelity level.
В первом operational уровне нельзя заявлять точность деформации или DEM.
Практический reference:
[Copernicus EGMS ATBD](https://library.land.copernicus.eu/products/European_Ground_Motion_Service_Algorithm_Theoretical_Basis_Document_v4.html).

### C3. Связь как услуга

Расширить product delivery до declared demand/coverage/throughput/latency SLA:
handover, beam/channel allocation, fairness, gateways, competing customers,
rain fade для выбранной полосы, при необходимости pointing/terminal limits.
RF waveform/протоколы и коммерческий service simulator — разные fidelity levels.

### C4. LEOP и ввод в эксплуатацию

Детамблинг, power-positive attitude, установление связи, начальная навигация,
проверка подсистем, safe mode и ввод payload в работу. Требуются конкретные
ADCS actuator/sensor profiles, а не универсальная команда «commission».
Метрики: время первого контакта, выполнение процедур, ресурс/безопасность,
выход из нештатного режима. Дальше — сценарии payload calibration.

### C5. Инспекция и обслуживание

Развить positional proximity до camera field-of-view/illumination/occlusion,
оценки состояния цели, облёта и безопасного отхода. Далее отдельным ядром:
uncooperative tumbling target, contact/capture, coupled mass/inertia,
docking/refuelling. Нельзя маркировать standoff waypoint как completed docking.
Практический контекст:
[ESA active debris removal](https://www.esa.int/articles/active-debris-removal).

### C6. Завершение эксплуатации

Disposal planning, reserve, passivation sequence и контроль достижения
заявленных terminal orbit/energy условий. Атмосферный вход, разрушение и
наземный риск — самостоятельная модель с отдельной валидацией; существующий
orbit-lowering не считать её реализацией.

### C7. Навигационные и атмосферные измерительные миссии

PNT service/clock estimation, GNSS radio occultation, научные измерения,
калибровочные сеансы и расписание astronomical observations. Для каждой
нагрузки нужен свой measurement/noise/validity contract. Эти направления
расширяют класс задач, но ниже по очереди из-за стоимости новой физики.

### C8. Лунная ретрансляция и навигация

После Earth-centric qualification: multi-body dynamics, occultation,
light-time, lunar surface/orbit terminals, PNT clock и asymmetric links.
Нельзя перенести LEO scene сменой радиуса планеты.
Reference: [NASA LunaNet](https://www.nasa.gov/communicating-with-missions/lunanet/).

## Общий стандарт для каждой новой постановки

1. Зафиксировать задачу клиента, допустимые решения и проверяемый terminal
   acceptance до реализации policy. Экономические коэффициенты объявлять,
   не выдавать synthetic revenue за измеренный коммерческий эффект.
2. Переиспользовать native clock, resources, products и ownership; указать
   совместимость с другими исполнителями и явно отклонять неподдержанные сочетания.
3. Разделить truth, public current state, delayed measurements и forecasts.
   Добавить тесты отсутствия утечек, включая косвенные timing/size поля.
4. Подготовить позитивные, негативные, recovery и infeasible controls;
   независимый oracle для маленьких экземпляров, если задача допускает его.
5. Проверить rollback, resume, idempotency, partial progress и replay данных.
   SFT eligibility отдельно от RL outcome; privileged teacher явно маркировать.
6. Создать split по орбитам/географии/датам/аппаратам/нагрузке, а не только
   random seed. Конфигурацию, acceptance thresholds и бюджет заморозить до test run.
7. Измерить физическую ошибку и learning throughput раздельно. Записать scope,
   допуски, ошибки, failures и воспроизводимую локальную команду. CI не требуется.

## Как доказывать превосходство

Утверждение «лучший во всём» сейчас не обосновано. Basilisk поддерживает
подробные spacecraft simulations и HIL; Tudat имеет propagation/estimation/
mission-design возможности. Их сильные стороны надо учитывать, а не сравнивать
число наших wrappers с числом чужих tutorials:
[Basilisk](https://avslab.github.io/basilisk/),
[Tudat](https://docs.tudat.space/en/latest/).

Benchmark разделить на три независимые оси:

- Физика: одинаковые forces/frames/epochs/integrators, независимые numerical
  references, trajectory/access/pointing/RF errors и sensitivity к шагу.
- Миссия: одни заявки/активы/сроки/условия, одинаковая информация и budgets,
  value delivered, violations, latency, fuel и сравнение с heuristic/optimizer.
- AI platform: truthful observability, tool validity, replay/resume, dataset
  integrity, split leakage, messages/tokens, wall time/memory и observed
  качество LLM policies. Scripted teacher не является результатом LLM.

Отсутствующий у конкурента task wrapper обозначать N/A, а не нулём качества.
Фиксировать версии и адаптеры, публиковать локальные scripts и failures.
Для бизнес-гипотезы первый фокус: A1–A4, затем B1/B3. Остальные направления
расширять после общей квалификации; это не обещание завершить всю космическую
физику одним обновлением.

## Порядок крупных реализаций

1. A1: access calendar + long native episode + independent comparison.
2. A2: adaptive final-product relay + общий ground/CPU/ISL план.
3. A3/A4: urgent requests + product utility/processing trade-offs.
4. B1/B3: mission-preserving avoidance и delayed fault diagnosis.
5. B2/B4: длинная реконфигурация и distributed causal control.
6. C1/C2/C3: heterogeneous sensing, paired acquisitions, service SLA.
7. C4–C8: отдельные payload/vehicle profiles и новая необходимая физика.

Для каждого блока commit/push выполняет пользователь. Изменения package
sources требуют нового source-bound acceptance; исторические receipts
предыдущих версий сохраняются без переписывания.
