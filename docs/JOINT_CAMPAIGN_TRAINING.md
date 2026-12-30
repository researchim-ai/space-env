# Совместное управление: цели миссии и SFT/RL

Следующий блок уже реализован отдельно:
[Joint feedback guidance](JOINT_FEEDBACK_GUIDANCE.md) выбирает импульсы
по новым joint-наблюдениям без supplied schedule. Ниже сохранён контракт
первоначального schedule-following корпуса и оценщика.

Блок от 20 ноября 2026 объединяет атомарную joint-сессию с существующим
CampaignSession и trainer-only оценкой орбитальной цели. Теперь можно
исполнять команды, обновлять совместную навигацию и получать награду за
**физический исход миссии**, а затем экспортировать проверяемые SFT/RL-эпизоды.

Два API:

- `AtomicJointCampaignSession` — native endpoint campaign и joint EKF под одним
  commit; интерфейс `step(choices, expected_revision=..., ...)`;
- `industrial.joint_campaign.JointCampaignSession` — JSON tool adapter,
  kind `joint_campaign`, совместимый с IndustrialEpisode/restore/export_training.

Это Earth central gravity, два аппарата, один endpoint phase, Cartesian
датчики, известные импульсы/GCRS/RTN burns и номинальная масса. Каталог
физических рецептов остаётся 40: восемь новых эпизодов — варианты одной
постановки исполнения коррекции, а не восемь физических моделей.

## Цель и ограничения

CampaignSpec должен явно включать `sensor_orbit_evaluation=True` и содержать
одну фазу с абсолютными `orbit_state`/`orbit_elements` условиями на deadline.
Используется прежний контракт CampaignSession; его ограничения не ослаблены.
Промежуточные physical goal limits не поддерживаются. В TaskSpec goal
по-прежнему отсутствует, чтобы residuals не попали в sensor-task view.

Можно объявить прежние `orbit_constraints`: радиальный коридор, расход
топлива выбранного актора, полный резерв командного импульса, radial envelope
и попарный keepout. Constrained sensor campaign допускает только конечную
тягу и coast/cancel: наличие импульсного template в таком каталоге отклоняется
даже если агент его ещё не выбрал. Без orbit_constraints joint core продолжает
поддерживать импульсы согласно предыдущему контракту.

Огибающие проверяют сохранённые native-кубические интерполянты, а не
физическую ошибку траектории. `unresolved` — не успех. P не является
доказательством безопасности: sensor covariance, ошибки модели и интервальная
геометрия имеют разные области применимости.

## Атомарность и причинность

Вся подготовка происходит на приватных кандидатах:

1. CampaignSession восстанавливается из checkpoint и исполняет native-шаг.
2. На endpoint вычисляются физическая цель и ограничения.
3. Joint-кандидат получает доставленные raw-пакеты и известные команды,
   пересчитывает историю с номинальной массой и отменами.
4. Формируются награда, feedback, публичное наблюдение, history/cache.
5. После проверки источников и сериализации публикуются все компоненты.

Ошибка оценки цели, joint update или сериализации откатывает одновременно
траекторию, топливо, состояние campaign, joint P, revision и cache.
Общий checkpoint охватывает campaign, native task и совместное оценивание.
Восстановление повторяет каждый шаг и проверяет hash ответов/состояния.

До deadline физические goal residuals не вычисляются, даже если time tolerance
цели допускает широкое окно. Объявленные target vectors, допуски и ограничения
публичны в `mission`; actual errors, фактический расход и минимумы расстояния
остаются в `metrics()` доверенного оценщика. В agent view есть только joint
оценки/P, nominal propulsion, каталог, расписание и feedback команды.

Достижение deadline завершает миссию естественно, в том числе при совпадении
с native decision limit. Прерывание лимитом раньше deadline — truncation и
неуспех. Смена исходников/зависимостей запрещает продолжение старого checkpoint;
старые записи не перепривязываются к текущей реализации.

## Награда

Повторяется принятый контракт agent campaign:

\[
r=r_{native}+\Delta N_{completed}-\mathbf1_{failed}-P_{constraints}.
\]

В примерах native delivery reward до endpoint равен нулю. Успех даёт +1,
промах −1. Достижение координат ценой одного нарушения топливного бюджета
даёт −2: неуспех миссии и отдельный штраф ограничения. Один и тот же
терминальный результат не начисляется новым переходом повторно: новый
запрос после завершения отклоняется; idempotent retry возвращает старый ответ.
IndustrialEpisode не допускает повторного использования decision key
в качестве нового model call.

Сравнение выполняется с native truth, а не с ошибкой оценки агента.
Цель по оценке может казаться достигнутой, но миссия всё равно провалится,
если фактическая траектория не проходит заявленные допуски.

## Пример и экспорт

Пример из репозитория (`examples` не является wheel API):

```python
from examples.modeling.joint_campaign_study import case, policy
from space_env.industrial.agent import IndustrialEpisode, export_training
from space_env.industrial.joint_campaign import JointCampaignSession
from space_env.simulation.snapshot import canonical_json

configuration, problem = case("burn")
episode = IndustrialEpisode(JointCampaignSession(configuration),
    policy_origin="scripted_public", max_calls=8,
    task_text=problem["brief"]+" Public schedule: "+canonical_json(problem))
while not episode.done:
    view = episode.observe()
    index = view["revision"]
    episode.call(str(index), canonical_json({
        "expected_revision": index, "idempotency_key": str(index),
        "action": policy(view, problem),
    }))
record = episode.record()
export_training(record, "artifacts/my-joint-episode-rl.jsonl")
export_training(record, "artifacts/my-joint-episode-sft.jsonl", format="sft")
```

Export выполняет cold native/tool replay. SFT допускает только успешные
эпизоды без ошибок/отказанных tool-действий; RL сохраняет и отрицательные
исходы. Полные configuration/checkpoint/metrics — privileged record;
в training row идут causal messages и скалярные rewards/labels, не truth ledger.

```bash
python -m examples.modeling.joint_campaign_study --output artifacts/my-joint-campaign
python -m examples.modeling.joint_campaign_study --audit --output artifacts/my-joint-campaign
python -m pytest -q tests/test_joint_campaign.py tests/test_atomic_joint_task.py
```

## Полученные данные

Восемь восьмисекундных эпизодов, 32 tool decisions:

- `burn`: конечная коррекция 4 с, успех;
- `coast_fail`: та же цель, отсутствие коррекции, неуспех;
- `cancel`: ранняя остановка длинного template на объявленной второй секунде,
  цель для двухсекундной тяги достигнута;
- `early_stop_fail`: преждевременная остановка при цели для четырёхсекундной
  тяги, неуспех;
- `engine_bias_fail`: скрытая ошибка thrust/Isp, номинальный план не проходит
  строгую фактическую цель;
- `fuel_fail`: координатная цель достигнута, топливный бюджет нарушен;
- `clear_coast`: объявленная пассивная цель, успех без тяги;
- `dropout`: номинальный план с полной потерей измерений, физическая цель
  достигнута в данной синтетической модели.

**8 RL / 4 SFT rows**, по одному эпизоду на строку. Все — `train`,
`scripted_public`. Teacher следует **открыто заданному расписанию тяги**:
выбирает старт/отмену по объявленному времени. Он не решает оптимальное
планирование и не использует joint P для closed-loop guidance. Ошибочные
варианты — преднамеренные baseline controls. `fuel_fail` проверяет приоритет
ограничений при невыполнимом бюджете для заданного плана. Эти отрицательные
примеры не выдаются за успешные demonstrations.

Это начальные данные для обучения исполнению миссии через инструменты,
а не внешний industrial benchmark. Нет held-out split, inference или
обучения Qwen/другой LLM, доказанной статистической устойчивости либо
превосходства над другими симуляторами. Короткий dropout-успех не доказывает
устойчивость к произвольной потере связи.

## Проверки

**321 тест прошёл**: 304 в расширенном joint/navigation наборе и 17 проверок
совместимости прежних industrial agent/campaign API. Включены 26 новых:
endpoint-only truth, награды, ошибка цели, топливо, unresolved keepout,
truncation, deadline на decision limit, rollback оценщика/фильтра/ответа,
checkpoint/adapters, SFT eligibility и подделки training rewards/labels.

Аудит повторяет восемь эпизодов из рецептов, проверяет полный tool replay,
все поля training row (включая rewards/return/success), provenance и SFT
eligibility. Отрицательный аудит отклоняет подмену public observation,
изменённую RL-награду и SFT-файл для неуспешной миссии.

Wheel установлен отдельно и проверен из `/tmp`: успешная и fuel-fail миссии,
checkpoint, verified RL/SFT export и отказ экспорта неуспеха в SFT. Все 412
`.py/.json` файлов пакета совпали с исходниками. Ruff и `git diff --check`
прошли; CI не добавлен.

Артефакты: `artifacts/joint-campaign-20261120/`. Acceptance:
[JOINT_CAMPAIGN_TRAINING_V1.json](acceptance/JOINT_CAMPAIGN_TRAINING_V1.json).
Экспорты installed smoke используют собственные wheel checkpoints и
отделены от основного корпуса editable study.

## Следующие блоки

1. Closed-loop guidance по joint relative mean/P с изменением плана при
   новых измерениях, ресурсными и keepout ограничениями.
2. Разнообразные геометрии/длительности, оба активных аппарата, задержки
   разных каналов, явные development/test splits и сравнение политик.
3. Known perturbed forces, оценивание mass/engine bias и ADCS uncertainty.
4. Быстрый fork вместо холодной копии, multi-phase сенсорные кампании и
   измеренный большой масштаб. Physical error bounds/Pc/flight calibration
   остаются незакрытыми отдельными задачами.
