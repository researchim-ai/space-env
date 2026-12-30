# Выбор исполнителей в Mission Workbench

Mission Workbench теперь объединяет два вида сценариев. Прежние EO-профили
имеют заданные назначения A/B и выбирают маршруты. Новые `allocation*`
профили позволяют агенту выбирать камеру для каждой заявки из её
`eligible_actors`. Это подключение существующих unallocated-choice задач
и joint-action planner к сквозному интерфейсу, не новый физический движок.

## Что агент действительно решает

В близкой синтетической группировке работают три камеры и два шлюза.
Поступают шесть заявок двумя волнами: в t=0 и t=12 с. Горизонт — 60 с,
у каждой заявки свои публичные приоритет и deadline. В начале видны только
три заявки. Каталог предоставляет варианты съёмки/обработки каждой
допустимой камерой и варианты доставки через два шлюза.

Агент выбирает совместимые **команды**, а не редактирует поле владельца:

1. Выбор imaging-команды определяет камеру, реально начинающую съёмку.
2. Native lifecycle атомарно закрепляет исполнителя заявки; raw-продукт
   создаётся в памяти именно этого аппарата.
3. Обработка возможна только при локальных входных данных и закреплённом
   workspace. Выбранный шлюз получает готовый продукт через native custody.
4. Успех заявки требует подтверждённой наземной доставки. Обновление
   таблицы назначений или выбор маршрута сами по себе успехом не являются.

Существующий `BaselinePolicy(route_aware_rolling)` выполняет bounded
current-window joint-action search: до 32 кандидатов и 512 search nodes
на решение, шаг управления 1 с. Он учитывает текущие приоритеты, дедлайны,
pointing/geometry masks, занятость ресурсов, память, состояние продукта,
получателя и наземного приёмника. Применяются ограничения action slots,
запрет двух одновременных съёмок одной заявки, дублирования processing job
и конфликтующих передач в один receiver. Native admission остаётся
окончательной проверкой: допустимость отдельных masks не равна допустимости
произвольного batch.

Это не глобальный оптимизатор миссии и не прогноз будущих contact windows.
Поиск ограничен и может сообщать `omitted_candidates` /
`search_budget_exhausted` в `allocation_decision(...)["planning"]`.
Baseline пересоздаётся для каждого current-window решения; его межшаговые
cooldown/RNG heuristics не используются как отдельное скрытое состояние.
Фактическая история и занятость сохраняются native runtime.

## Причинный публичный контракт

`CampaignConfiguration.publish_allocation` по умолчанию false, поэтому
прежние кампании сохраняют прежний observation surface. В allocation-режиме
добавляются:

- `planning_input`: существующий тип `PlanningInput`, построенный trusted
  bridge из текущих public наблюдений и статических resource claims;
- `request_assignments`: для уже выпущенных заявок — `actor`, `status`,
  `eligible_actors`. Actor взят из native lifecycle, а не из предположения
  планировщика. До начала съёмки он null;
- `allocation_scope`: область применимости контракта.

Bridge заменяет внутренний catalogue на уже отфильтрованный public catalogue
кампании и удаляет вспомогательные action metadata для невидимых заявок.
Planning input не содержит будущих request IDs, evaluator goals, private
configuration или предвычисленных outcomes. Current RF/receiver gates
накладываются до поиска. Future fault/recovery schedules не передаются.

Допуск камеры — статическое разрешение, а не гарантия готовности прямо
сейчас. Состояние payload, geometry и занятость дополнительно ограничивают
команды. В restricted-профиле недопустимые комбинации отсутствуют в
каталоге; native lifecycle независимо проверяет eligibility.

## Профили

- `allocation`: все три камеры допустимы для каждой заявки.
- `allocation-fault`: payload первой камеры неисправен с начала миссии;
  планировщик должен использовать оставшиеся камеры.
- `allocation-restricted`: у каждой заявки свой набор из двух допустимых
  камер, вместо общего выбора из трёх.
- `allocation-blocked`: ISL недоступны; съёмка и обработка не подменяют
  наземную доставку. Неуспех сохраняется в RL, но не становится SFT.

Это четыре условия **одной конструктивной геометрии**, а не четыре
независимых физических миссии. `catalogue_seed` меняет opaque labels и
порядок, не орбиты и не физические данные; это не held-out geometry split.
Наблюдения ideal-current, централизованные: sensor-estimated control и
распределённая автономия в этот профиль не добавлены.

## Запуск

```bash
python -m space_env.industrial.workbench run --profile allocation \
  --output artifacts/my-allocation
python -m space_env.industrial.workbench verify artifacts/my-allocation
```

В Python:

```python
from space_env.industrial.workbench import MissionWorkbench
from space_env.industrial.allocation import allocation_decision

w = MissionWorkbench({"profile": "allocation"})
public = w.observe()["observation"]
decision = allocation_decision(public)
print(decision["action"], decision["planning"])
w.baseline_step(public["revision"])
print(w.observe()["observation"]["request_assignments"])
```

В API доступны прежние `/api/mission-workflows` routes. В UI выбирайте
«Свободное назначение: 3 камеры»; прямая ссылка —
`/mission-workflows?profile=allocation`. Таблица показывает подтверждённых
исполнителей и eligible actors. Идентификаторы действий остаются opaque;
политика читает структурированные commands вместо разбора имён.

В `MissionWorkbenchSpec` allocation defaults автоматически равны
`horizon_sec=60` и `release_sec=12` (для этого профиля — gap между волнами).
Произвольные значения отклоняются. Прежние EO defaults 120/30 не меняются.
Число presets теперь восемь: четыре исходных EO и четыре allocation.

Эпизоды, timeline, report, RL и SFT идут через тот же verified bundle путь,
что [исходный Workbench](MISSION_WORKBENCH.md). Timeline содержит причинную
историю подтверждённых назначений. Поиск не получает trainer record;
SFT/RL export не включает private checkpoint в messages. Scripted baseline
не объявляется внешней LLM; inference/training attestation остаётся false.

## Проверки и границы

Тесты проверяют отсутствие невыпущенных заявок в обоих public catalogues,
согласованность revision/clock, отсутствие mutation public input, уникальные
joint intents, три разных native owner, локальный raw-продукт, отказ payload,
eligibility, отсутствие receiver conflicts и checkpoint continuation.
Нативные полные прогоны проверяют последующую обработку, custody и delivery,
а не только первый assignment. Export и policy trace пересчитываются.

После начала съёмки переназначение не телепортирует продукт другому аппарату.
В этом блоке нет переноса незавершённого CPU workspace, повторной съёмки после
потери артефакта, универсального task auction, peer-to-peer consensus или
разрешения всех фазовых конфликтов наперёд. Geometry, аппараты и topology
пока заданы семейством задач. Произвольные реальные запросы не гарантированно
выполнимы, а native success не подтверждает аппаратную калибровку.

Следующие шаги: явные capability contracts для пользовательских аппаратов,
динамические отмены/приоритеты в этом же workflow, безопасная политика
повторной съёмки и восстановления частичных задач, разные геометрии и
независимый LLM benchmark. Отдельно нужны compact observations для контекста
LLM и ускорение повторного replay при больших объёмах dataset export.

## Пакетная подготовка данных без повторного исполнения каждой строки

`prepare_training(record)` делает собственную копию record и выполняет
полный `verify_episode` ровно один раз, затем строит RL и допустимую SFT
строки из этого проверенного снимка. Существующий `export_training` сохраняет
свой контракт отдельной обязательной проверки. Форматы строк не менялись.

Workbench save и verify используют batch preparation: по одному полному
replay на каждую операцию вместо отдельных повторов для RL/SFT. Проверка
bundle по-прежнему пересчитывает public timeline/report и сравнивает
канонические training bytes. Нет externally supplied «verified» token,
source-only cache или пропуска проверки траектории. Тест сравнивает batch
строки с одиночными exports побайтно, считает фактические verify calls,
проверяет owned snapshot и отклонение подделанного record / не-train split.

Это сокращение повторной работы, не обещание фиксированного ускорения
на любом компьютере. Большие наблюдения и повторные физические вычисления
по-прежнему требуют compact observation schema и дальнейшей оптимизации.

## Измеренный результат блока

На одной конструктивной геометрии завершены четыре native эпизода:

- `allocation`: 6/6 доставок, 29 решений, t=29 с; используются три камеры.
- `allocation-fault`: 6/6, 30 решений, t=30 с; все съёмки выполняют только
  camera-01 и camera-02, неисправная camera-00 не становится владельцем заявки.
- `allocation-restricted`: 6/6, 29 решений, t=29 с; каждое назначение входит
  в индивидуальный набор из двух допустимых камер.
- `allocation-blocked`: 0/6 доставок, 60 решений, t=60 с; native failure,
  несмотря на выполненные стадии до передачи. SFT не создаётся.

Сохранены **4 train RL rows / 3 SFT rows**, 148 tool decisions. Каждый
эпизод прошёл native replay перед экспортом и полную проверку bundle;
все baseline-действия повторно выведены из public observation. Это четыре
scripted regression demonstrations, не независимая статистическая выборка
и не результат обученной LLM.

Прошли **144 выбранных теста**, включая 9 allocation tests и 4 batch-export
tests; также ruff, JavaScript syntax check и `git diff --check`. В wheel
отдельно проверены native binding трёх владельцев, 8 CLI presets и короткий
replay-verified bundle без SFT для budget failure. Сверены 420 package
`.py/.json` файлов и три изменённых UI asset с source.

Chromium выполнил создание миссии, первый совместный шаг, 6/6 доставок,
скачивание record и desktop/mobile проверку без JavaScript errors или
горизонтального переполнения. Подписи команд человекочитаемы, исходные ID
сохранены. Браузерный episode полностью совпал с CLI, включая hash.

Исходный длинный qualification process завершился сигналом 143 после двух
готовых проверенных bundles. Эти результаты сохранены; оставшиеся два
варианта выполнены отдельными stages run/save/verify на том же source
snapshot. Дополнительные нативные cold replays не заменены проверкой одних
hashes. Предварительные pre-batch артефакты остались отдельными, без
перепривязки к новым sources. Editable metadata `0.24.0` и wheel `0.134.0`
сохранены раздельно; checkpoints между ними не переносились.

Итоговые raw bundles, wheel, screenshots и staged runner лежат в ignored
`artifacts/mission-allocation-qualified-20261120`; измеренная сводка и hashes —
`docs/acceptance/MISSION_ALLOCATION_V1.json`. Для локальной студии можно открыть
[allocation Workbench](http://127.0.0.1:8894/mission-workflows?profile=allocation).
CI, commit и push не выполнялись.
