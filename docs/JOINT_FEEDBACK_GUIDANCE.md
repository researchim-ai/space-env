# Управление по совместной оценке состояния

Продолжение — [Execution gain estimation](EXECUTION_GAIN_ESTIMATION.md):
отдельный opt-in augmented filter исправляет сохранённый delayed-underpowered
пример. Ниже описан первоначальный nominal-filter baseline и его ограничения.

Блок от 20 ноября 2026 добавляет public-only rolling controller: на каждом
шаге выбирается двухсекундный pulse либо coast по текущему joint posterior,
объявленной конечной цели и ограничениям. После новых измерений решение
вычисляется заново. Расписание тяги для feedback не передаётся.

Это **scripted feedback baseline**, не обученная LLM/RL-модель и не глобальный
оптимизатор миссии. Sim native/EKF сохраняет прежнюю центральную физику;
новое — прогнозирование кандидатов, использование cross-covariance,
screening и данные решений с проверенными native-исходами.

## Прогноз и выбор

`joint_guidance_decision(view, settings=None)` принимает только публичное
наблюдение AtomicJointCampaignSession. Объекты runtime/ephemeris/metrics,
истинные состояния и коэффициенты ошибок двигателя API не принимает.

Каждый доступный кандидат — одна finite-burn команда, затем coast до deadline;
`wait` означает coast на всём прогнозе. Повторное планирование выполняется
после одного decision interval, а не после исполнения всего прогноза.

Средние обеих платформ и полная P прогнозируются тем же nominal engine:

\[
\dot v_i=-\mu r_i/\|r_i\|^3+F_i\hat d_i(x_i)/m_i(t),\qquad
\dot P=AP+PA^T+GQG^T.
\]

RTN-базис пересчитывается по интегрируемому состоянию; Jacobian учитывает
производную RTN steering. Масса убывает по nominal Isp. Q берётся из
объявленного `control.prediction_acceleration_psd_si`, а не подбирается
по hidden truth. Начало UTC прогнозной дуги переносится на время posterior.

Dense output DOP853 даёт состояния и P на прогнозной сетке, на конце pulse
и на deadline. По умолчанию сетка 2 с. Независимый fixed-step RK4 проверяет
mean для R/T/N-pulses; direct command replay проверяет endpoint mean/P.
Это точность declared nominal prediction, не граница реальных ошибок.

Для прошедших screening кандидатов минимизируется

\[
J=\|r(H)-r_*\|^2/\epsilon_r^2+
\|v(H)-v_*\|^2/\epsilon_v^2.
\]

Вариант с меньшим J не обязательно проходит конечную цель: это cost,
а не метка успеха. Success/reward устанавливает только native endpoint
оценщик. Контроллер не оценивает thrust bias или массу как скрытые состояния;
он корректирует действия по новым Cartesian-оценкам.

## Cross-covariance и screening

Для дистанции двух аппаратов используется полная совместная covariance:

\[
D=[-I_6\ I_6],\quad P_{rel}=DPD^T
=P_a+P_b-C_{ab}-C_{ab}^T.
\]

Проверки на прогнозной сетке:

- радиус выбранного актора с запасом `k sqrt(trace(Prr))` и execution margin;
- попарная дистанция с `k sqrt(trace(Prel,rr))` и execution margin;
- полный резерв командного импульса;
- инженерная верхняя граница расхода топлива при объявленных thrust/Isp bounds;
- требование иметь команду после `command_after_sec`, если оно включено в goal.

Резерв не возвращается после отмены:

\[
I_{after}=I_{reserved}+F\Delta t,\qquad
m_{bound}=I_{after}s_{F,max}/(I_{sp} s_{Isp,min}g_0).
\]

Это conditional engineering bound при корректности объявленных коэффициентов.
Execution position margin — эвристика роста pulse-ошибки с ограничениями тяги,
массы и отклонения направления; он не включает доказанные ошибки гравитации,
интегратора, интерполяции или пропущенных состояний двигателя.

Коэффициент `sigma_multiplier=3` **не означает 99,7% безопасности**. P может
быть некалибрована, bias не моделируется, сетка может пропустить сближение
между отсчётами. Непрерывная physical safety и Pc не реализованы. Native
keepout в конце по-прежнему проверяет собственные сохранённые интерполянты.

Если ни один кандидат не проходит screening, статус —
`abstain_no_screened_plan`, команда fallback — `wait`. Он не объявляется
безопасным. `sampled_plan_selected` тоже не является гарантией достижения
цели, native admission или безопасности между отсчётами.

## Публичный контракт и применимость

В campaign observation добавлены `known_controls`, `guidance_budget` и
объявленная prediction Q. Это командные значения и резервирование, не
фактическая тяга, масса или приватные resource residuals.

Первая политика поддерживает одну absolute `orbit_state` цель одного актора,
такой же actor в orbit constraints, два joint-аппарата, finite GCRS/RTN pulses
ровно на текущий decision interval. Другой аппарат прогнозируется пассивным.
Оба аппарата должны находиться на idle pulse boundary; продолжающаяся
конечная тяга отклоняется, а не молча заменяется coast. Multi-actor одновременный
выбор, OrbitElements goal и долгие burn/cancel планы остаются будущей работой.

Горизонт guidance — до 120 с, каталог до 32 записей, прогнозная сетка до
128 состояний с учётом pulse boundaries. Deadline/длительности должны
соответствовать task-каталогу. Нужны невырожденные RTN frames. Основная
simulation session сохраняет свои более широкие пределы; эти лимиты —
именно applicability новой политики. Быстрый fork ещё не реализован.

## Использование

```python
from space_env.navigation.joint_feedback import joint_feedback_mission
from space_env.navigation.joint_guidance import joint_guidance_decision
from space_env.industrial.joint_campaign import JointCampaignSession

case = joint_feedback_mission({"profile": "underpowered"})
session = JointCampaignSession(case["configuration"])
while not session._done:
    decision = joint_guidance_decision(session.observe())
    session.step(decision["action"], expected_revision=session.revision,
                 idempotency_key=str(session.revision))
assert session.metrics()["success"]
```

`screening` в decision содержит candidate costs, причины отклонения,
резервы и модельные margins. Они выводятся из публичных входов и сохраняются
в planning trace. Это не скрытые native diagnostics.

## Восемь контрольных эпизодов

Все — 20 с, шаг 2 с, один исходный орбитальный профиль/seed. Target строится
отдельным RK4 для номинальной T+ коррекции 8 с. Положение допускает 0,25 м,
скорость 0,03 м/с. Профили позволяют комбинировать engine mismatch и
nominal/delayed/blackout наблюдения. Они явно синтетические.

- **nominal feedback:** 4 T+ pulses, успех;
- **70% thrust feedback:** 6 T+ pulses, успех;
- **70% thrust open-loop:** прежние 4 pulses, неуспех;
- **70% thrust + blackout:** feedback также выбирает 4 pulses, неуспех;
- **130% thrust feedback:** 3 pulses, успех;
- **70% thrust + 2 с задержки:** 6 pulses с более поздним шестым включением,
  цель пропущена; пример сохранён как неуспех;
- **тесный fuel budget, feedback:** 1 pulse, coast далее; цель не достигнута,
  но лимит соблюдён, reward −1;
- **тот же fuel budget, open-loop:** 4 pulses, бюджет превышен, reward −2.

Первые сравнения показывают изменение действий после измерений, а не
использование скрытого коэффициента двигателя. Blackout-контроль важен:
без наблюдений оценщик не узнаёт mismatch. Задержанный неуспех показывает
ограничение шестимерного nominal filter без engine-bias state. Нельзя
утверждать по одному seed статистическое превосходство или общую устойчивость.

Получены **8 RL / 3 SFT rows**, все `train`, `scripted_public`.
Всего 80 tool decisions; успешные SFT содержат 30 решений. Negative attempts
сохранены в RL, failed missions в SFT не экспортируются. Это уже feedback,
а не supplied schedule teacher; сама политика по-прежнему написана вручную.
LLM-инференс и обучение не запускались; development/test splits отсутствуют.

## Проверки и воспроизведение

```bash
python -m pytest -q tests/test_joint_guidance.py tests/test_joint_guidance_reference.py
python -m examples.modeling.joint_feedback_study --output artifacts/my-joint-feedback
python -m examples.modeling.joint_feedback_study --audit --output artifacts/my-joint-feedback
```

**341 тест прошёл** в общем regression наборе, включая 3 независимых RK4
reference checks. Включены 20 новых проверок: forecasts/P, ownership,
изменение решения по public target, влияние cross-covariance на keepout,
топливо/полный резерв, idle boundaries и ошибочные входы. Исчерпанное
номинальное топливо/недопустимая аппаратура отклоняют отдельный pulse,
не ломая оставшиеся coast/candidate forecasts. Неудача базового coast
остаётся явной ошибкой применимости, не маскируется fallback-решением.

Аудит восстанавливает политику из декодированных public tool views,
сопоставляет каждое действие и planning cost, отдельно воспроизводит native
episode, проверяет все поля training rows и eligibility. Подмены выбора,
cost и RL rewards отклоняются. Сохранены и все неуспехи.

Wheel установлен отдельно и проверен из `/tmp`: feedback/open-loop при
70% thrust, native/tool replay и SFT/RL export. Все 414 `.py/.json` файлов
пакета совпали с исходниками. Ruff и `git diff --check` прошли; CI не добавлен.
Wheel-экспорты используют собственную environment identity и не смешиваются
с основным editable-study корпусом.

Артефакты: `artifacts/joint-feedback-qualified-20261120/`. Acceptance:
[JOINT_FEEDBACK_GUIDANCE_V1.json](acceptance/JOINT_FEEDBACK_GUIDANCE_V1.json).

Предварительная серия `artifacts/joint-feedback-20261120` сохранена с прежним
source binding как historical snapshot до обработки невалидных кандидатов.
Она не перепривязана и не входит в текущую qualification.

## Следом

1. Оценивание engine/mass bias и latency-aware guidance, чтобы работать
   с сохранённым delayed-underpowered неуспехом.
2. Более длинные планы с отменой активной тяги и согласованными shared
   ресурсами; совместный выбор действий двух аппаратов.
3. Held-out геометрии/длительности/шумы, много seeds, статистика ошибок,
   стоимости управления, расходов и нарушений.
4. Physical error bounds, независимая валидация и масштабирование без
   полного cold replay. Текущий screening эти задачи не закрывает.
