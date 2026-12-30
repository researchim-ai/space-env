# Поэтапная доступность продуктов и профиль длительной миссии

## Что добавлено

`space_env.scaling.phased.phased_fleet_workload` создаёт воспроизводимую
fixed-ephemeris mission с несколькими эпохами готовности продуктов. Вход —
`PhasedFleetSpec`, расширяющий существующий `FleetWorkloadSpec`: 1–64 аппарата,
до 16 плоскостей, 2–8 эпох, до 1023 продуктов, горизонт до 21600 секунд.
Существующие ограничения decision budget и геометрии остаются в силе.

```python
from space_env.scaling.phased import phased_fleet_workload

workload = phased_fleet_workload({
    "id": "three-epochs",
    "actors": 4, "planes": 2, "products": 12,
    "release_epochs": 3,
    "horizon_sec": 7200.0, "decision_sec": 60.0,
    "min_completion_fraction": 0.25, "repeats": 1,
})
```

Для каждого продукта заранее задаются `ready_sec` и deadline его эпохи.
Полные раунды аппаратов распределяются по эпохам, поэтому каждый аппарат имеет
хотя бы один продукт в каждой эпохе. Исходная спецификация не изменяется.
Группировка сохраняет один native clock, историю продуктов, заряд, расход энергии,
память и состояния операций; сброс между эпохами не выполняется.

Это **предзагруженные metadata products с отложенной готовностью**: не физическое
создание новых EO-снимков и не имитация поступления новых внешних заявок.
Орбиты предварительно распространяются с J2, затем исполняются через fixed
ephemerides. Наземные станции, как в исходном synthetic fleet workload, привязаны
к начальной геометрии; они не перемещаются к поздним продуктам. Эта постановка
не заменяет coupled bus, ориентацию или динамические манёвры.

В `ground_outage` все станции недоступны на весь горизонт. Для этого контроля
нужно явно задать `min_completion_fraction=0.0`; upper bound также фиксируется
в ноль. Положительные service floors задаются до исполнения и не изменяются
по результатам. Неуспех baseline остаётся неуспехом, даже если replay корректен.

## Профилирование

`space_env.scaling.profiling.profile_workload(workload, top=24)` выполняет
существующий native `measure` с отдельными cProfile-интервалами. Стадии:
initialize, execution, fork, checkpoint, evidence, replay, export; при локальном
restore также prefix_execution, prefix_checkpoint и resume. Профиль стадии
охватывает интервал от её метки до следующей, поэтому может включать соседние
служебные действия. Каждый вывод ограничен 1–100 top functions, default 24.

```bash
python -m space_env.scaling.profiling workload.json profile.json --top 24
python -m examples.modeling.phased_profile_study --output /tmp/phased-study
python -m examples.modeling.phased_wide_study --output /tmp/phased-wide
```

Для каждой функции сохраняются file/line/name, primitive/total calls, self и
cumulative seconds. Cumulative времена вложенных вызовов перекрываются:
их нельзя складывать. Профиль относится к текущему потоку Python, не всем
потокам native libraries. Активный внешний profiler не перезаписывается:
такой запуск отклоняется. При исключении native execution profiler отключается.

Профилирование не передаёт diagnostic counters политике, не отключает native
replay, quality gates или verified export. Оно добавляет overhead: instrumented
latency/RSS нельзя выдавать за обычный throughput или SLA. Обычные budgets
сохраняются и могут быть нарушены из-за overhead; это не скрывается.
Метрики `decision_wall_sec` и `process_peak_rss_bytes` естественно отличаются,
физические метрики и sealed trace/backend witnesses сравниваются отдельно.

`profile_workload` не запускает restart producer: fresh-process continuation
остаётся задачей `run_scale`. Локальный checkpoint/restore поддерживается.
CLI profiler сам по себе синхронный; recipe запускает его в отдельном subprocess
с workload timeout. Это не очередь задач и не hard RSS limiter.

## Проверка и границы

`phased_profile_study` замораживает manifest до запуска: два аппарата в двух
плоскостях, шесть продуктов, три эпохи, горизонт 7200 секунд. Для nominal и
ground_outage исполняются direct и fresh-process-restored варианты; отдельно
в свежих процессах строятся профили nominal/outage. Сравниваются trace/backend
digests и физические метрики, а также выполняется native replay/verified export.
Все service failures остаются в знаменателе. Файлы результатов и временные
показатели сохраняются локально, без CI или обращения к моделям/API.

Прогон на два часа здесь означает длительность native mission clock,
а не два часа wall time, гарантированную связь или обработку EO-пикселей.
Число спутников, эпох и длительность нельзя одновременно экстраполировать
на максимальные schema bounds без отдельных измерений.

Артефакты: `artifacts/phased-profile-20261204/`. Следующие блоки: независимые
станции и multi-orbit service sweeps, насыщенные EO/CPU/ISL workloads, delayed
distributed control и аппаратные сравнения. Эти задачи не закрываются
профилированием или успешным исполнением synthetic metadata campaign.

## Локальный результат 4 декабря 2026

Четыре непрофилированных прогона достигли native clock 7200 секунд, каждый
с 120 решениями. Nominal доставил вовремя 4 из 6 продуктов; outage — 0 из 6.
Парные direct/continuation trace и backend digests совпали. Зафиксированный
до запуска nominal floor 0.25 пройден; это не утверждение о доставке всех продуктов.
Native quality/replay/export и resource budgets пройдены. Профилированные
nominal/outage повторяют trace, физические метрики и backend witnesses controls.

Итоговые артефакты — `accepted-study`, `accepted-tests.xml`, `accepted-dist`,
`accepted-installed-smoke.json`. Другие прогоны — промежуточные версии.
Receipt: [`PHASED_FLEET_PROFILING_V1.json`](acceptance/PHASED_FLEET_PROFILING_V1.json).
85 тестов покрывают phased inputs, профилирование, fleet scaling и worker progress.
Установленный wheel отдельно проверен короткой миссией с native replay/export
и source parity; он не выдаётся за второй независимый двухчасовой benchmark.

Дополнительный `wide-study`: 8 аппаратов, 4 плоскости, 24 продукта,
три эпохи и 7200 секунд native clock. Nominal доставил вовремя 12/24,
ground outage — 0/24. Все четыре direct/continuation прогона прошли gates;
trace и backend state совпали в парах. Restore выполнялся после 41 решения
(2460 модельных секунд), после начала второй эпохи. Это свидетельство сохранения
ранних результатов и расходов ресурсов при продолжении, а не проверка
mid-command interruption: команды этой постановки исполняются на границах шагов.
Manifest wide recipe отдельно сравнен с замороженным manifest по digest.

В профиле двухаппаратного nominal исполнения наблюдалось около 20,5 млн
рекурсивных вызовов `copy.deepcopy`; в replay — около 20,9 млн. Это счётчики
инструментированного Python-прохода, не миллионы физических операций.
Основная следующая цель оптимизации — ownership-safe native snapshots и
повторное копирование неизменяемых определений. Такой fast path ещё не добавлен:
он потребует доказательств изоляции fork и парных native witnesses.

## Следующие незакрытые критерии

- Независимая наземная сеть: замороженная матрица орбит и фиксированных станций,
  все zero-contact пары в знаменателе, отдельные service и integrity outcomes.
- Насыщенные EO/CPU/ISL: несколько аппаратов и конкуренция за память, радио,
  энергию; checkpoint с частично выполненными операциями; одинаковая custody,
  products и ledger после direct/restore, без инъекции готовых EO-продуктов.
- Distributed control: задержки наблюдений и команд, явные timestamps и
  отсутствие мгновенного доступа к удалённому состоянию в агентских observations.
- Физическая квалификация: заявленные области применимости и допустимые ошибки,
  независимые сравнения и отрицательные controls для каждого fidelity profile.

Это критерии следующих этапов, а не функции, подтверждённые текущим receipt.
