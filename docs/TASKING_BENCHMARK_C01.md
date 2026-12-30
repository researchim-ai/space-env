# C01-A: benchmark заказа ДЗЗ от заявки до пригодной доставки

4 декабря 2026. Реализован первый ограниченный пакет коммерчески ориентированной
[очереди C01–C06](COMMERCIAL_PRODUCT_PRIORITIES.md): воспроизводимый runner
для plain geographic optical missions, native replay и per-order delivery metrics.
Это основа пилота, не завершение C01 или квалификация промышленного внедрения.

## Контракт и запуск

`TaskingBenchmarkSpec` задаёт ID, список sealed cases и политики. Поддерживаются
до 16 cases, до 8 политик и не более 64 сочетаний. ID уникальны внутри списков.
Каждый case должен иметь schema `space-env.geodata-mission/1`, явно заданную
optical quality и пройти существующую повторную компиляцию `verify_geo_mission`.
Adaptive/mosaic/SAR cases намеренно не принимаются этим профилем.

```bash
python -m examples.modeling.tasking_benchmark_study --output /tmp/tasking-c01
python -m space_env.industrial.tasking_benchmark manifest.json /tmp/client-tasking
```

Recipe создаёт пять явно synthetic controls: clear, cloud, poor GSD, полный
отказ станции и два заказа, конкурирующих за одну камеру и короткий deadline.
Для каждого выполняются public reactive heuristic и idle negative control.
Это benchmark metadata-продуктов с native footprint/quality evidence,
обработкой и destination delivery; реальные изображения не рендерятся.
Облака и аппаратные параметры заданы как synthetic, не измерены на спутнике.
Широта других уже существующих mission families не означает их поддержку C01-A.

## Алгоритм клиента

```python
from space_env.industrial.tasking_benchmark import run_tasking_benchmark

# manifest['policies'] = [{'id': 'client', 'kind': 'callback'}]
def factory():
    # Новый экземпляр/состояние для каждого case.
    def decide(agent_view):
        return my_policy(agent_view)  # возвращает native action envelope
    return decide

result = run_tasking_benchmark(
    manifest, '/path/to/new-output', policy_factories={'client': factory},
)
```

Все политики получают одинаковое полное public agent observation, одинаковые
tool schema/task text и бюджет конкретного case. В callback не передаются
case ID, configuration, source manifest, operator geography или evaluator report.
Передаётся принадлежащая callback копия view; её мутации не меняют runtime.
Native admissions не обходятся. Фабрики должны ровно соответствовать callback
политикам; скрытое переиспользование состояния политики между cases не требуется.

Callback — trusted локальный Python, в этом пакете с scripted provenance.
Remote LLM inference/аттестация, стоимость токенов, компактный transport/read-tools
и жёсткий wall-time лимит политики сюда не входят. Budget ограничивает число
решений, не время зависшей Python-функции. Это не security sandbox или server
job queue. Финансовая модель и provider endpoints также не добавлены.

## Что проверяется и сохраняется

До исполнения замораживается manifest. Каждая ячейка получает свежий Workbench
и короткий уникальный числовой каталог. Завершённый record сохраняется через
официальный `save_mission` с полным native replay; bundle затем независимо
читается через `verify_mission` со вторым полным replay. RL/SFT остаются в
официальных bundle files. Нет разрешения caller «уже проверено» или skip flag.

После replay evaluator читает native lifecycle и сопоставляет весь declared
request denominator с case mapping. Успешный заказ требует native completed,
destination delivery к deadline и достаточной usable delivered coverage.
Deadline использует ту же 4-ULP численную границу, что native lifecycle.
Качество acquired product само по себе доставкой не считается.

Per-order report содержит native acquisition-completion и delivered timestamps,
end-to-end duration от release, post-acquisition delivery duration, usable area/
fraction, status/reason и evidence presence. Это реальные timestamps симуляции,
а не время ближайшего agent observation. Время начала съёмки/reaction time
не подставляется из guessed cadence. Для ещё не видимой заявки coverage остаётся
`null`, а не выдуманным нулевым измерением. Площади отдельных заказов не
объявляются уникальной суммарной площадью при перекрывающихся AOI.

Отдельно сохраняются rejected calls, tool-call exhaustion, native decision-budget
truncation, resource accounting и training formats. Native truncation не
переименовывается в физическую infeasibility. Ошибки callback/исполнения/replay
дают error row и остаются в числе attempts/orders; для них начисляется ноль
подтверждённых выполнений и показывается число unverified orders.

Итоговые summary имеют полные знаменатели. Latency lists содержат только
успешные заказы и прямо помечены successful-only. `integrity_passed` означает
наличие replay-проверенных результатов всех ячеек, не достижение всех целей,
отсутствие rejected calls или достаточную полезность политики. Итоговый JSON
записывается атомарно последним; существующий output не перезаписывается.

## Интерпретация и следующие пакеты

Idle — negative control, не конкурентный промышленный планировщик.
Смешанная stress-матрица не оценивает реальную вероятность выполнения SLA:
для этого нужны распределения спроса/погоды/отказов и данные заказчика.
Текущая recipe использует одну активную камеру на caller-owned scene; это не
проверка большой распределённой EO-группировки или custody replanning.

Следующий C01-B: фиксированное расписание и клиентский baseline, multi-camera
competition, входящие/отменяемые заявки и сохранение начатых продуктов при
replanning, per-policy wall-time supervision. C02: явные договорные tariffs и
раздельный ledger затрат/выручки после согласования исходных параметров.
C04: holdouts и инструментированный local LLM run; генерация bundle не считается
обучением модели. Общая коммерческая очередь остаётся открытой.

Локальные артефакты: `artifacts/tasking-c01-20261204/`. Итоговые прогоны —
`accepted-study`, `accepted-tests.xml`, `edge-tests.xml`, `installed-study`
и `installed-smoke.json`. Другие прогоны относятся к промежуточным версиям.

## Локальный результат

10 ячеек (5 cases × 2 policies), у каждой политики знаменатель 6 заказов.
Reactive: clear 1/1, competition 1/2; cloud, poor GSD и station outage — 0/1.
Idle: 0/6. Все ячейки прошли bundle save/readback replay без rejected calls
и без budget truncations. Это qualification механизма, не рыночный SLA или
сравнение с промышленным планировщиком. Native delivery timestamp успешных
заказов — около 5,35416 секунды; observation после доставки приходит в 6 секунд.

38 уникальных тестов прошли, включая callbacks, полные знаменатели,
непоступившие заявки, native truncation и rejected action без положительного SFT.
Установленный wheel отдельно проверен clear/idle controls и source parity
423 модулей. Receipt: [`TASKING_BENCHMARK_C01_A_V1.json`](acceptance/TASKING_BENCHMARK_C01_A_V1.json).
