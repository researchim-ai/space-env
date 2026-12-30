# Owned container snapshots без нового sharing

4 декабря 2026. По профилю phased fleet основная нагрузка лежала в рекурсивном
копировании scalar/container-деревьев. Изменены два ограниченных участка:

1. `MissionRuntime.fork` использует существующий `owned_copy` для своего
   control-plane graph. JSON definition заранее копируется в общий memo:
   Pydantic deepcopy модели `ScenarioSpec` затем использует эту принадлежащую
   fork копию. Ссылки, повторяющиеся между definition и остальным graph,
   остаются повторяющимися внутри копии.
2. `ReferenceBackend.capture` клонирует `__dict__` **точного** класса
   `ReferenceDownlinkMission` через `owned_copy` с заранее зарегистрированным
   clone mission. Для subclasses/extensions сохраняется `copy.deepcopy`.

`owned_copy` уже существует в библиотеке: exact built-in dict/list и атомы
копируются с memo, другие типы используют стандартный deepcopy. Он не менялся.
Ни определения, ни списки эфемерид не объявлены immutable и не разделяются
новым fast path с родителем. NumPy arrays и нестандартные объекты сохраняют
обычный fallback. Новые публичные флаги, кеши, physics shortcuts и skip-replay
не добавлены.

Dynamic backend capture, native интеграция, ADCS/thermal и reward не изменены.
Существующий append-only режим committed audit/cache в fork также не изменён:
это не расширение обещаний о мутациях любых приватных полей backend.
Функция fork сохраняет существующую блокировку и требования truth permissions.

## Контроль корректности

`tests/test_snapshot_copy.py` сравнивает native checkpoints с исходными
алгоритмами, проверяет ownership конфигурации, shared aliases внутри clone,
циклы, NumPy storage, subclass deepcopy hook и rollback после частичной
мутации backend с ошибкой. Planning checkpoints сравниваются по всем
семантическим полям; host wall-time/RSS measurements и зависящий от них seal
не должны совпадать между независимыми запусками. Оригинальные records не
переписываются. Native restore каждого исходного sealed record проверяется
как обычно.

```bash
python -m pytest -q tests/test_snapshot_copy.py tests/test_native_copy.py \
  tests/test_runtime_tasks.py tests/test_runtime.py tests/test_stage_profiling.py
python -m examples.modeling.snapshot_copy_study \
  --output /tmp/snapshot-original.json --actors 8 --original
python -m examples.modeling.snapshot_copy_study \
  --output /tmp/snapshot-owned.json --actors 8
```

`--mode ground_outage` добавляет отрицательный service control;
`--instrument` включает отдельный cProfile-проход и число вызовов deepcopy.
Выходной файл должен быть новым. Baseline в recipe — прежние алгоритмы
fork/fixed capture под текущими исходниками, а не другая историческая сборка.
Снимки исходных функций сохранены в локальных артефактах.

## Область измерений

Матрица: 2 и 8 аппаратов, nominal и outage, исходный и оптимизированный
алгоритм, 7200 секунд native clock. В каждой ячейке выполняются native run,
fork, checkpoint, полный replay и verified dataset export. Профилирование
nominal на 2 аппаратах запускается отдельно от обычных timing cells.
Сравниваются workload binding, полные физические metrics (без явно host-полей),
trace/backend digests и число экспортированных строк. Failed mission goals
не превращаются в успешные; service floors остаются замороженными.

Локальные измерения — одна пара на ячейку, по два конкурентных worker.
CPU scheduling, startup и порядок запусков влияют на время и RSS. Поэтому
эта матрица не является latency distribution, SLA, доказательством скорости
любого workload или аппаратной калибровкой. Профиль показывает Python call
counts; cumulative times вложенных функций перекрываются.

Артефакты: `artifacts/snapshot-copy-20261204/`. Следующие отдельные этапы:
профиль dynamic/coupled backends, насыщенные EO/CPU/ISL workloads, независимая
квалификация физических моделей и delayed distributed control. Этот fast path
не отменяет их и не подтверждает «превосходство над всеми симуляторами».

## Локальный результат

В nominal на 2 аппаратах полный измеренный проход занял 13,19 секунды
для исходного алгоритма и 11,16 для owned; на 8 аппаратах — 57,21 и 49,65.
Outage controls: 13,21/11,17 и 55,35/47,42 соответственно. Это одна пара на
ячейку при конкурентной локальной нагрузке, а не утверждение о таком ускорении
на другом оборудовании или в других постановках. Генерация входной орбиты
в эти времена не входит; native execution, fork/checkpoint/replay/export входят.

Во всех четырёх парах совпали физические метрики, trace/backend digests,
число exported rows и gates. В отдельном cProfile nominal на 2 аппаратах
рекурсивных вызовов `copy.deepcopy` стало 7 207 542 против 41 992 695.
Это меньше Python dispatch, а не меньше шагов интегратора или проверок replay.

200 тестов прошли: 120 runtime/owned-copy/task/profiling и 80 coupled/full-orbit/
momentum-unloading. Wheel отдельно проверен короткой native-миссией,
ownership fork, replay/export и parity всех 422 Python modules; это не
второй восьмиаппаратный benchmark. Исторические source-bound records и receipts
не переписывались; для старых records требуется их исходная версия кода.

Итоговые свидетельства: `cells/*.json`, `final-tests.xml`, `coupled-tests.xml`,
`installed-smoke.json`. `base-tests.xml`/`tests.xml` относятся к промежуточным
прогонам и не входят в итоговый счёт. Receipt:
[`SNAPSHOT_OWNED_COPY_V1.json`](acceptance/SNAPSHOT_OWNED_COPY_V1.json).
