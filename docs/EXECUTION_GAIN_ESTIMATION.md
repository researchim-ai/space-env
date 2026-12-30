# Совместное оценивание состояния и исполнения двигателя

Блок от 20 ноября 2026 добавляет opt-in EKF с двумя log effective-acceleration
gain states. Он переносит корреляции RV/исполнение, повторяет оценивание при
поздних пакетах и использует полученную оценку в nonlinear прогнозе guidance.
Native truth, фактическая тяга и true mass оценщику не передаются.

Это не отдельная калибровка thrust, mass или Isp. Модель условна на
объявленной номинальной массе/Isp и оценивает множитель ускорения. Успех
в коротком synthetic-примере не является аппаратной валидацией.

Последующее [нелинейное consistency-исследование](EXECUTION_ESTIMATOR_CONSISTENCY.md)
на 768 прогонах выявило переуверенность gain marginal даже при matched
датчиках и недостаточное joint coverage при blackout. Исторические успешные
миссии ниже этого не опровергают: uncertainty calibration остаётся открытой.

Доступен также [опциональный cubature-прогноз](EXECUTION_CUBATURE_PREDICTION.md)
с 28 точками и ограничением нулевого continuous process PSD. Default EKF
и исторические результаты ниже сохраняют прежний смысл.

## Состояние и динамика

\[
z=[r_a,v_a,r_b,v_b,\eta_a,\eta_b]^T,\qquad\kappa_i=\exp(\eta_i).
\]

Размерность — 14. При выполнении известной конечной тяги:

\[
\dot v_i=-\mu r_i/\|r_i\|^3+
\exp(\eta_i)F_{cmd,i}\hat d_i(x_i)/m_{nom,i}(t),\qquad
\dot\eta_i=0.
\]

Mean log gain между измерениями постоянен. Ковариация допускает additive
white log-gain diffusion. Номинальная масса сохраняет прежний flow
`Fcmd/(Isp_nom*g0)` и rocket mass для импульсов. Неопределённость массы
не добавлена как отдельное состояние. Физическая истинная масса может
отличаться; тогда κ поглощает и часть этой ошибки.

В Jacobian добавлено:

\[
\frac{\partial\dot v_i}{\partial\eta_i}
=\exp(\eta_i)F_{cmd,i}\hat d_i/m_{nom,i}.
\]

RTN direction Jacobian по RV также умножается на exp(η). Используются
полная P14 и прежняя variational динамика `Pdot=AP+PAᵀ+Q`. Q включает
declared acceleration PSD и два log-gain PSD. Значения gain не воздействуют
на идеальный GCRS-импульс: это параметр модели конечной тяги.

Абсолютные/относительные Cartesian position measurements непосредственно
не измеряют gain. В H стоят нулевые столбцы η; обновление gain возникает
через RV/η cross-covariance. Используется Joseph-форма. Нельзя заменить эту
матрицу независимой scalar-подгонкой коэффициента без потери информации.

Настройки `ExecutionEstimationSettings`:

- `initial_log_gain=(0,0)` — начальные point gains равны 1;
- `initial_log_std=0.35` — Gaussian log-state standard deviation;
- `log_gain_psd_per_sec=1e-6` — variance rate, единицы 1/с.

`gain_at_log_mean` — exp(mean η), а не математическое ожидание lognormal κ.
Выдаваемый `log_gain_std` не является проверенной flight confidence.
Mean κ ограничен applicability `[0.25,4]`. Выход за него отклоняется
с ошибкой, не скрывается clipping. Это не усечённая Bayesian posterior
и не глобальное ограничение всех хвостов Gaussian log-state.

## Причинность, неопределённость и checkpoint

Augmented stream использует тот же received-packet ledger и command history:
measurement order — acquisition time, затем повтор всего known-control
пути до текущего времени. Поздняя коррекция η меняет и последующий прогноз
положения, а не только отображаемое значение gain. Контракт дублей, отмен
и rollback сохраняется.

Если аппарат не выполняет тягу, η не получает возбуждения через динамику.
Его начальная неопределённость не должна самопроизвольно исчезать. В примерах
B пассивен: gain point остаётся 1, log std сохраняется около 0,35. При
полном blackout mean gain A тоже остаётся начальным, несмотря на скрытый
коэффициент 0,7. Модель не узнаёт private engine settings из конфигурации.

Augmented checkpoint содержит settings и полный начальный P14. Восстановление
повторяет измерения/команды и сверяет текущий публичный belief hash.
Атомарные task/campaign checkpoints включают это состояние вместе с native
исполнением. Ошибка augmented update не оставляет потраченного committed
топлива или отдельного revision.

## Opt-in API

```python
from space_env.navigation.joint_feedback import joint_feedback_mission
from space_env.industrial.joint_campaign import JointCampaignSession
from space_env.navigation.joint_guidance import joint_guidance_decision

case = joint_feedback_mission({
    "profile": "underpowered", "sensor_profile": "delayed",
    "estimate_execution": True,
})
session = JointCampaignSession(case["configuration"])
while not session._done:
    decision = joint_guidance_decision(session.observe())
    session.step(decision["action"], expected_revision=session.revision,
                 idempotency_key=str(session.revision))
assert session.metrics()["success"]
```

При прямом создании AtomicJointTaskSession/AtomicJointCampaignSession
передаётся `execution_estimation={...}`; default `None` сохраняет прежний
12-state режим. Нулевые prior log variance и diffusion при η=0 воспроизводят
номинальный прогноз в пределах численных допусков.

В `joint_navigation.joint` сохранена прежняя форма — 12-state marginal.
Дополнительное `execution_estimate.posterior` содержит полный 14-state
posterior. Предоставлены point gain и log std по обоим акторам.
Фактических коэффициентов и hardware telemetry там нет.

Guidance при opt-in использует P14 вместе с RV/η correlations и текущими
log means. Проверяется совпадение 12-state marginal и augmented posterior;
при rebasing прогноза cross-covariance не обнуляется. Ранее определённые
engineering fuel/command bounds **не ослабляются** из-за fitted gain.
Sampled screening по-прежнему не является safety/Pc proof.

## Контрольные серии

Шесть парных 20-секундных эпизодов, тот же исходный orbit/seed и sensor noise:

- **70% thrust, latency 2 с, nominal filter:** цель пропущена;
- **тот же случай, augmented filter:** цель достигнута, 6 последовательных
  T+ pulses; финальный gain point A ≈0,71856, log std ≈0,05998;
- **130% thrust, latency 2 с:** цель достигнута, 3 pulses; gain ≈1,32415;
- **nominal thrust:** цель достигнута, 4 pulses; gain ≈1,00894;
- **70% thrust, blackout:** цель не достигнута; gain A остался 1,
  log std ≈0,35003;
- **тесный fuel budget:** бюджет сохранён, но цель не достигнута;
  запрет последующих pulses не снят оценкой исполнения.

В первом случае прежняя политика сделала шестое включение позже, после
паузы. Новый posterior позволяет выбрать последовательное продолжение
тяги и пройти заявленные native-допуски. Истинный thrust scale 0,7 не
равен точно оценённому effective gain — это ожидаемое различие оценивания,
nominal mass conditioning, шума и ограниченной наблюдаемости.

Все попытки сохранены: **6 RL / 3 SFT rows**, по 10 tool decisions в эпизоде.
Это вручную написанный adaptive feedback teacher, `train/scripted_public`.
Held-out split, LLM inference/training и статистическое превосходство
не заявляются. Эти примеры не доказывают исправления всех случаев задержки.

## Проверки

```bash
python -m pytest -q tests/test_execution_estimate.py
python -m examples.modeling.execution_feedback_study --output artifacts/my-execution-feedback
python -m examples.modeling.execution_feedback_study --audit --output artifacts/my-execution-feedback
```

**358 тестов прошли**, включая 17 новых: gain observability/blackout,
RV-gain cross-covariance против возмущённых траекторий, information-form
измерительное обновление, conditional means против отдельного RK4,
delayed/batch replay, impulses, invalid/clipped mean rejection,
checkpoint и native/joint rollback. Для finite differences выбран log-step
10⁻³: более мелкие шаги усиливают roundoff относительно общей GCRS координаты
порядка 7·10⁶ м; точность теста не ослаблялась.

Отдельный RK4 использует Fref=κFcmd и Isp_ref=κIsp_nom, чтобы сохранить
номинальный mass flow при проверке conditional-acceleration equations.
Это только математический эталон, не присвоение такого Isp настоящему аппарату.
Исследование не является независимой flight-калибровкой P или engine gain.

Аудит проверяет policy replay из публичных views, native/tool replay,
training rows целиком и eligibility; подменённые решения, награды и SFT
для неуспеха отклоняются. Wheel проверен из `/tmp` на nominal/augmented
delayed-паре, checkpoint и export; 415 `.py/.json` файлов совпали с исходниками.
Wheel-экспорты отделены от editable-study корпуса. Ruff и `git diff --check`
прошли; CI не добавлен.

Артефакты: `artifacts/execution-feedback-20261120/`. Acceptance:
[EXECUTION_GAIN_ESTIMATION_V1.json](acceptance/EXECUTION_GAIN_ESTIMATION_V1.json).

## Что остаётся

1. Multi-seed nonlinear consistency/coverage и misspecified priors; не считать
   PSD и уменьшение log std доказанной калибровкой.
2. Time-varying/directional execution errors, outlier gating, реальные
   relative sensors и clock/common navigation errors.
3. Масса/Isp/ADCS как отдельные механические модели и оценочные состояния
   только при достаточной наблюдаемости/независимых измерениях.
4. Два одновременно управляемых актора, длинные планы с burn/cancel,
   multi-phase миссии и быстрый fork. Physical safety bounds и Pc открыты.
