# Нелинейный прогноз joint RV и исполнения двигателя

Блок от 20 ноября 2026 добавляет opt-in spherical-radial cubature prediction
для `ExecutionControlledJointStream`. Он сохраняет прежние measurement
updates, атомарное исполнение, command/packet replay и public P14, но
заменяет first-order перенос среднего/ковариации нелинейным переносом
детерминированных точек. EKF остаётся режимом по умолчанию.

Это ответ на [consistency-исследование](EXECUTION_ESTIMATOR_CONSISTENCY.md),
обнаружившее переуверенность gain marginal и joint belief при blackout.
Добавление cubature само по себе не означает калибровку неопределённости.

## Математическая модель

Состояние прежнее: `z = [ra,va,rb,vb,ηa,ηb]`, размерность n = 14,
effective acceleration gain κ = exp(η). Номинальные масса и Isp известны;
κ не идентифицирует отдельно физические thrust/mass/Isp.

Для среднего m и PSD covariance P строится корень L, `LLᵀ = P`:

\[
X_i=m+\sqrt{n}L_{:,i},\quad
X_{n+i}=m-\sqrt{n}L_{:,i},\quad w_i=1/(2n).
\]

Каждая из 28 точек проходит полную нелинейную центральную динамику
и известную конечную тягу. RTN-базис рассчитывается по состоянию самой
точки, не замораживается на mean-орбите. Командный mass flow остаётся
детерминированным `Fcmd/(Isp_nom*g0)`, а ускорение умножается на exp(η).
Оба аппарата могут выполнять тягу одновременно. Импульсы, отмены и
поздние измерения используют прежние ledger-контракты.

После распространения через f:

\[
\bar m=\sum_i w_i f(X_i),\qquad
\bar P=\sum_i w_i(f(X_i)-\bar m)(f(X_i)-\bar m)^T.
\]

Сохраняются все cross-covariance RV/η и связи между аппаратами. Positive
weights не требуют вычитания отрицательно взвешенных ковариаций. Это
third-degree cubature, а не точное интегрирование exp(η) или всей posterior.
Разложение выполняется в нормированных по variance координатах: Cholesky
для положительно определённой P; symmetric eigensquare-root для singular P.
Только отрицательные eigenvalues в пределах существующего PSD roundoff
tolerance обнуляются. Jitter или искусственная добавочная covariance
для прохождения consistency-тестов не добавляются.

Прогноз пересобирает Gaussian moments через `cubature_step_sec` (по умолчанию
2 с, допустимо 0,25–5 с), а также на границах команд и измерений. Внутри
интервала точки интегрируются совместно DOP853. Поэтому это непрерывная
детерминированная динамика с периодической Gaussian projection, а не
particle filter с сохраняемыми частицами. Размер шага и event schedule
могут влиять на приближение; это часть объявленной модели.

Measurement model позиции линейна; остаётся прежний Joseph update по P14.
Нелинейный forecast может исправить часть ошибки переноса, но Gaussian
measurement update и projection не становятся точным Bayesian inference.

## Ограничения, которые не скрываются

- Для cubature сейчас требуется **нулевой continuous process PSD** как
  для ускорения, так и для log-gain. Ненулевой Q отклоняется при создании
  session. Шум измерений R поддерживается обычным способом.
- Всякая sigma point должна оставаться в Earth-orbit applicability и
  диапазоне gain `[0.25,4]`. Неприменимый forecast завершится ошибкой,
  без clipping. Это строже проверки одного среднего; широкий Gaussian
  prior может оказаться неприменимым, даже если его mean допустим.
- Gaussian tails вне sigma points не проверяются и не усекаются.
- Scalar gain не описывает направление тяги, временные ошибки датчика,
  неизвестную массу или неноминальный mass flow.
- Dense-output samples не меняют propagation boundaries или итоговый
  posterior. Они не являются continuous physical safety bounds.

## Использование

```python
from space_env.navigation.execution_estimate import ExecutionControlledJointStream

stream = ExecutionControlledJointStream(
    prior, propulsion,
    settings={"horizon_sec": 120.0},  # acceleration PSD по умолчанию нулевой
    execution_estimation={
        "prediction_method": "cubature",
        "cubature_step_sec": 2.0,
        "initial_log_std": 0.12,
        "log_gain_psd_per_sec": 0.0,
    },
)
```

В `AtomicJointTaskSession` / `AtomicJointCampaignSession` те же поля передаются
через `execution_estimation`. Поле `settings.acceleration_psd_si` тоже должно
быть нулевым. Mission factory feedback по умолчанию объявляет ненулевой Q;
его нельзя незаметно переинтерпретировать — для cubature нужна явно другая
конфигурация. Public observation сообщает `prediction_method`; checkpoint
сохраняет метод и шаг. Guidance forecast использует объявленный метод
и полный augmented posterior, а не переключается незаметно обратно на EKF.

## Проверки и сравнение

Новые проверки охватывают восстановление correlated/singular moments,
точный affine transport, отсутствие jitter при нулевой P, nonlinear
Gauss–Hermite/RK4 reference, dense-output invariance, delayed packet replay,
отмену тяги, дубли, atomic rollback, подмену метода в resealed checkpoint
и прохождение cubature через campaign restore / guidance forecast.

Независимая проверка нелинейных моментов использует 20-точечную одномерную
Gauss–Hermite quadrature по log-gain и отдельный RK4. Это численная проверка
условной модели на одной геометрии, а не flight data validation.

Сравнительный driver проводит EKF и cubature по одной и той же truth/noise
для каждого seed. По умолчанию seeds 128–191, которые не входили в первые
128 seeds исходного исследования. Включены все шесть прежних профилей,
с сохранением failed attempts и отрицательных результатов. Не производится
объединение временных отсчётов или парных методов в независимую выборку.
Смысл NEES/NIS, approximate chi-square bands и Wilson coverage intervals
тот же, что в [consistency-исследовании](EXECUTION_ESTIMATOR_CONSISTENCY.md).

Выполнено 64 seeds × 6 профилей × 2 метода = **768 retained attempts**;
все вычислены успешно, exact audit повторил обе ветки полностью.
Результаты относятся к новым seeds 128–191, а не к исходным 0–127:

- `matched`: gain coverage **84,4% → 96,9%**, joint coverage
  **82,8% → 90,6%**; mean gain NEES **3,630 → 1,774** при размерности 2.
- `blackout`: joint coverage **62,5% → 87,5%**, mean joint NEES
  **33,426 → 13,249** при размерности 14. Gain marginal не получает
  измерений и не меняется: его coverage 93,8% в обеих ветках.
- `biased_gain_prior`: joint coverage **12,5% → 43,8%**. Улучшение
  не устраняет bias: posterior нельзя считать откалиброванной.
- `underreported_noise`: joint coverage **0% → 0%**.
- `direction_error`: joint coverage **0% → 0%**.
- `passive_b`: joint coverage **85,9% → 89,1%**; gain B не обучается
  без возбуждения и сохраняет prior.

Стрелки означают EKF → cubature в одной парной серии. Это измеренные
доли с Wilson intervals в raw report, не заявление статистического
превосходства во всех условиях. Joint coverage matched/blackout остаётся
ниже номинальных 95%; близость mean NEES к размерности не доказывает
правильность хвостов. Нельзя переносить 96,9% gain coverage на полную
joint posterior или реальные аппараты. Смена propagation не исправляет
неправильную физическую/measurement модель.

```bash
python -m examples.modeling.execution_cubature_study \
  --output artifacts/my-cubature/comparison.json --seeds 64 --start-seed 128 --audit
python -m pytest -q tests/test_execution_cubature.py tests/test_execution_cubature_study.py
```

Output должен быть новым. Audit пересчитывает оба метода, все seeds,
сырые error/covariance, статистику и source/environment identity. Старые
receipt/episodes остаются историческими снимками и не перепривязываются
к новым source hashes.

Локально прошёл **401 регрессионный тест**, включая 24 новых; ruff и
`git diff --check` также прошли. Собранная wheel `0.134.0` проверена из
`/tmp`: 416 package `.py/.json` файлов совпали с source, выполнены ещё
48 smoke trials с exact audit и совпадением первых четырёх seeds каждой
ветки с основной серией. Campaign restore и cubature guidance forecast
проверены также в установленном пакете. Эти 48 trials не добавляются
к основному знаменателю 768.

Editable metadata сообщает `0.24.0`, wheel — `0.134.0`; environment identities
сохранены отдельно, checkpoints между ними не переносятся. Raw comparison,
smoke и wheel лежат локально в ignored `artifacts/execution-cubature-20261120`.
Сводка и хеши снимка: `docs/acceptance/EXECUTION_CUBATURE_PREDICTION_V1.json`.

## Следующие блоки

1. Поддержать continuous stochastic process noise с проверкой его влияния
   на моменты, вместо безусловного добавления `Q*dt` к nonlinear forecast.
2. Проверить Gaussian projection и measurement update при biased priors,
   в разных геометриях/длительностях и на независимых seeds.
3. Добавить наблюдаемые direction-error states и проверку R/ошибок времени;
   затем подключать их к двум активно управляемым аппаратам в guidance.
4. Измерить производительность длинных планов; добавить bounded fast fork
   с сохранением causal replay и source-bound checkpoint semantics.

Внешние физические error bounds, flight-calibrated uncertainty и Pc остаются
открытыми. Это не сравнительный benchmark конкурентов. Новых SFT/RL
демонстраций и LLM training/inference данный блок не заявляет.
