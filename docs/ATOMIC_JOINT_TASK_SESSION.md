# Атомарное исполнение миссии и совместное оценивание

Продолжение от 20 ноября — [Joint campaign training](JOINT_CAMPAIGN_TRAINING.md):
endpoint CampaignSession, физические цели/ограничения и verified SFT/RL
подключены отдельной `AtomicJointCampaignSession`. Ниже сохранён контракт
исходной task-сессии без миссионного оценщика.

Блок от 18 ноября 2026 объединяет native TaskSession и
[controlled joint replay](CONTROLLED_JOINT_NAVIGATION.md) в
`AtomicJointTaskSession`. Один шаг подготавливает исполнение команд,
доставку измерений, совместную оценку, feedback и публичное наблюдение.
Оба компонента становятся текущими только после успешной подготовки всего
перехода. Это устраняет необходимость вручную согласовывать два commit.

Это центральная сессия двух аппаратов: Earth central gravity, GCRS-импульсы,
конечная GCRS/RTN-тяга, отмены и Cartesian-датчики с задержками/потерями.
Новые физические силы и типы миссий не добавлены; каталог остаётся 40 рецептов.
Сессия пока не поддерживает CampaignSession, mission goals или общий
IndustrialEpisode API. Примеры — заданные планы, не новый SFT/RL-корпус.

## Контракт одного шага

```text
проверить request / revision / identity
  → восстановить приватный native-кандидат
  → восстановить приватный joint-кандидат
  → выполнить команды и продвинуть native-время
  → получить доставленные raw-пакеты и известные команды
  → пересчитать joint-состояние до того же времени
  → сформировать и проверить весь ответ
  → опубликовать оба кандидата, revision и запись idempotency
```

Оригинальные исполнители не передаются коду подготовки на изменение.
Исключение до commit оставляет прежними оба состояния, расход, командные
ID, revision, history и cache. Это проверяется в том числе после того,
как приватный native-кандидат уже выполнил тягу и израсходовал топливо.

Внутри одного процесса используется `RLock`. Два одинаковых конкурентных
запроса получают один результат и одну выполненную команду. Два разных
запроса с прежним revision не могут оба пройти. Это in-memory контракт
симулятора, не распределённая durable-транзакция.

Есть два разных исхода отказа:

- **Native admission отказал:** штатный переход с `feedback.accepted=false`;
  время и оценивание продвигаются согласно TaskSession, отказанная команда
  не появляется в журнале исполненных известных манёвров.
- **Валидация запроса или подготовка шага завершилась исключением:** перехода
  нет. Например, неизвестный ID действия отклоняется валидацией; переполнение
  packet ledger после native-исполнения откатывает весь подготовленный шаг.

## Начальная согласованность

Конструктор принимает `scenario`, `task`, `prior`, `settings=None`, `seed=None`.
Номинальные propulsion-параметры выводятся из конфигурации орбит, не задаются
второй независимой копией. При отсутствии settings process PSD составляется
из двух объявленных sensor acceleration PSD с нулевым межаппаратным блоком.
Пользователь может передать полную допустимую Q отдельно.

Проверяются:

- ровно два joint-актора, две орбиты и два Cartesian-датчика;
- общая буквально одинаковая UTC-эпоха и горизонт до 3 600 с;
- совпадение начальных means/marginal P с sensor settings;
- central gravity без J2, drag, SRP, third-body;
- роли, управляющие этими акторами, и каталог только импульсов/тяги/отмен;
- согласование sensor control profile с кадром конечной тяги;
- профиль импульсов до 100 м/с, допустимая covariance исполнения;
- не более 128 решений, отсутствие goals, environment events, inject и request binding.

Внутри используется прежний `ControlledJointStream`: сохраняются
cross-covariance, номинальная масса, RTN Jacobian, порядок событий и
причинный replay доставленных пакетов. Ошибки фактической тяги/Isp остаются
в native truth и не передаются оценщику. P не включает uncertainty массы,
двигателя или ориентации. Изначально объявленная cross-covariance не
восстанавливается из отдельных native EKF.

## Наблюдение и ответы

`observe()` возвращает единственную совместную оценку в `joint_navigation`:
полное состояние/P, относительное состояние/P, номинальную массу,
счётчики доставленных пакетов и диагностические innovations/NIS.

В `control` находятся статический каталог команд, роли/action slots,
допустимые длительности, горизонт, оставшийся бюджет решений и объявленные
номинальные propulsion-параметры. Это декларативная маска: native admission
может отказать в действии. Динамическая оптимизация допустимости по joint P
ещё не реализована.

Native marginal posteriors, геометрия truth, actual mass, injected bias,
конфигурация сенсоров и checkpoint в agent view не выдаются. Ролевых
распределённых наблюдений у этой сессии нет: контроллер центральный.

`step` возвращает `revision`, `elapsed_sec`, `reward`, `discount`,
`terminated`, `truncated`, `feedback`, `observation`. Reward/feedback
сохраняют контракт TaskSession. Без mission goal этот reward не оценивает
успех навигации/избегания; завершение по горизонту также не означает успех
физической миссии. Это следует учесть до формирования обучающего benchmark.

## Идемпотентность и checkpoint

Запрос соответствует `TaskDecision`: `choices`, `expected_revision`,
`idempotency_key`, `advance_sec`. Повтор **всего того же запроса** возвращает
исходный ответ даже после последующих шагов или завершения эпизода.
Изменение revision или действия под прежним ключом — конфликт.
Запрос, завершившийся исключением, ключ не занимает.

Checkpoint хранит нормализованную конфигурацию, model sources, environment
identity, историю запросов с hash ответов, revision и hash совместного
свидетеля состояния. Свидетель охватывает compact native checkpoint,
joint checkpoint и terminal/truncation flags. Восстановление повторяет все
шаги, проверяет каждый ответ и конечное состояние, восстанавливая cache.
Пересчитанный внешний seal сам по себе не обходит проверку replay.

Смена исходников или зависимостей обнаруживается перед шагом, после
подготовки и при checkpoint/restore. Старые эпизоды не перепривязываются
к новым исходникам. Checkpoint/configuration предназначены доверенному
исполнителю, а не agent observation.

## Пример

Из репозитория (`examples` не является wheel API):

```python
from examples.modeling.atomic_joint_study import configuration
from space_env.navigation.joint_task import AtomicJointTaskSession

sim = AtomicJointTaskSession(**configuration("rtn_cancel"))
sim.step({"a": ["burn_a"]}, expected_revision=0,
         idempotency_key="start", advance_sec=2.)
restored = AtomicJointTaskSession.from_checkpoint(sim.checkpoint())
result = sim.step({"a": ["stop"]}, expected_revision=1,
                  idempotency_key="stop", advance_sec=2.)
assert restored.step({"a": ["stop"]}, expected_revision=1,
                     idempotency_key="stop", advance_sec=2.) == result
assert result["observation"]["joint_navigation"]["control_count"] == 1
```

Native-кандидат пока создаётся через cold replay. На длинном эпизоде это
дорого: есть жёсткий лимит 128 решений. Быстрый snapshot/fork с той же
атомарностью и измеренное масштабирование остаются будущей работой.

## Проверки и артефакты

```bash
python -m pytest -q tests/test_atomic_joint_task.py tests/test_joint_controls.py \
  tests/test_joint_stream.py tests/test_joint_navigation.py \
  tests/test_joint_navigation_study.py tests/test_navigation_measurements.py \
  tests/test_navigation_controls.py tests/test_navigation_finite_forces.py \
  tests/test_relative_envelope.py tests/test_rtn_uncertainty.py tests/test_execution_errors.py
python -m examples.modeling.atomic_joint_study --output artifacts/my-atomic-joint
python -m examples.modeling.atomic_joint_study --audit --output artifacts/my-atomic-joint
```

**278 тестов прошли**, включая 31 новый: четыре стадии fault injection,
реальное переполнение packet ledger после манёвра, источник/окружение,
восстановление cache, конкурентные запросы, terminal/truncation,
подделки checkpoint и начальная согласованность профилей.

Шесть восьмисекундных серий, 30 public views и 24 перехода:

- `rtn_blackout`: тяга без измерений;
- `rtn_cancel`: ранняя отмена с запомненной эпохой;
- `dual_burn`: одновременная RTN-тяга A и GCRS-тяга B;
- `impulse_then_rtn`: импульс, затем тяга на уменьшенной массе;
- `biased_rtn`: скрытые ошибки исполнения и номинальный оценщик;
- `busy_rejected`: повторная команда занятому аппарату, три принятых
  решения из четырёх, без дублирования исполненных манёвров.

Для пяти прежних профилей joint views совпали по полному содержимому с observer bridge.
Все серии имеют идентичное продолжение после checkpoint на четвёртой
секунде. Аудит воспроизводит конфигурации, полные public traces, переходы,
checkpoint, diagnostics и summary. Проверяются подмены posterior, feedback
и summary с пересчитанным seal. Отдельный rollback witness фиксирует,
что топливо потрачено только кандидатом, а committed revision/масса
и checkpoint после исключения остались прежними.

Wheel проверен из `/tmp`: три профиля, replay и checkpoint; 410 `.py/.json`
файлов совпали с исходниками. Ruff и `git diff --check` прошли. CI не добавлен.

Артефакты: `artifacts/atomic-joint-20261118/`. Acceptance:
[ATOMIC_JOINT_TASK_SESSION_V1.json](acceptance/ATOMIC_JOINT_TASK_SESSION_V1.json).
LLM-инференс, обучение и новый SFT/RL export не запускались. Короткие
синтетические серии не доказывают flight calibration или лидерство симулятора.

## Далее

1. Объединить эту транзакцию с CampaignSession и trainer-only terminal goals,
   чтобы можно было оценивать именно выполнение миссии.
2. Guidance по joint relative P, ограничения топлива/keepout, новые геометрии
   и native-оцениваемые scripted SFT/RL данные с отрицательными случаями.
3. Перенос known perturbed forces, оценивание engine/mass bias и ошибки ADCS.
4. Быстрый fork, long-horizon/held-out consistency, несколько активных
   аппаратов и измеренная производительность. Physical error bounds и Pc
   остаются отдельными незакрытыми направлениями.
