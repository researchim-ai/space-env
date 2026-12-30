# Календарь доступности и многовитковый мониторинг

Реализация от 26 ноября 2026. Первый блок плана
[промышленных миссий](INDUSTRIAL_MISSION_EXPANSION_20261125.md): общий
геометрический календарь, его использование в adaptive/revisit, независимая
проверка выбранной динамики и длительное продолжение native executor.
Это не завершение всех 16 направлений и не квалификация 24–72 часов полёта.

## Календарь

В adaptive specification opt-in поле находится рядом с `mission` и `revisit`:

```json
{
  "access_calendar": {
    "search": {
      "scan_sec": 30.0,
      "root_tolerance_sec": 0.001,
      "max_evaluations": 200000
    },
    "max_pairs": 256,
    "max_total_evaluations": 200000
  }
}
```

`{}` включает эти defaults. Без поля прежняя сериализация case не меняется.
Calendar строится на исходных номинальных траекториях объявленных камер,
targets текущего candidate bank и ground destination. Он не использует
расписание закрытых отказов, будущую облачность, ресурсы или private events.
Он не продвигает часы и не создаёт продукты/заявки. Это условный forecast,
не новый clock или исполнитель. SDK `build_calendar` допускает несколько
станций; adaptive workflow пока использует свой единственный destination.

Для целей переиспользуется native `acquisition_windows`: WGS84 point,
elevation, off-nadir, range, освещение и declared availability. Ground окна
ищутся по положительному margin `elevation - min_elevation` на том же
provider. Границы уточняются bracketed root search; от неклиппированных
границ отступает `root_tolerance_sec`. Acquisition opportunity также должна
вмещать `minimum_dwell_sec` сенсора.

Для точки GCRS `r(t)`, наземной точки `g(t)` и локальной нормали `u`:

\[
\mathrm{elevation}(t)=\arcsin\frac{u^T R(t)(r(t)-g(t))}{\|r(t)-g(t)\|}.
\]

`R` переводит GCRS в ITRS, а `g(t)` здесь выражена в GCRS. Это geometrical
visibility без атмосферной рефракции, рельефа, радиопомех и свободного терминала.
Положительная геометрия не доказывает continuous tracking или качество снимка.

Budget проверяется до поисков по числу actor/entity пар и размеру сетки;
фактические evaluations учитываются общим счётчиком. Исчерпание бюджета
вызывает ошибку вместо публикации неполного календаря как полного.
Поиск bounded: до 512 пар, 2 млн evaluations; значения строгие и finite.
Окна уже шага сетки могут быть пропущены; root tolerance — численная точность
найденного пересечения, а не физическая погрешность модели.

## Наблюдение и исполнение

Agent observation получает `access_calendar`: `as_of_sec`, hash исходного
календаря, interval и оставшиеся окна для уже опубликованных географических
целей. Будущая скрытая заявка не раскрывается этим API. Возвращаются копии,
а не изменяемые внутренние структуры. SHA исходного календаря связан с
траекториями, геометрией targets/sensors/stations и настройками поиска.

Revisit baseline в состоянии idle ограничивает coast ближайшей публичной
границей календаря и границами окна мониторинга. При pending chains/commands
сохраняется короткий decision step. Clock, орбиты, батарея, тепло и продукты
продолжаются через native `advance`: перескок между окнами не является reset.
Private fault clipping остаётся внутри исполнения; опубликованная длительность
idle не раскрывает время будущего отказа. Агент может выбрать другой допустимый
шаг: forecast boundaries не являются новыми физическими запретами.

Current health/pointing, admission, slew/settling, footprint, quality, CPU,
memory, RF и destination ACK по-прежнему определяют реальный результат.
Calendar не гарантирует исход и не устраняет ошибочные решения baseline.

Компактный transport сохраняет revision/hash-bound доступ к разделу даже
в минимальном fallback; operator получает полный view. Workbench показывает
до 12 ближайших окон с actor, target/station и временем от начала миссии.
Report/timeline и replay сохраняют forecast отдельно от actual outcomes.

## Независимые сравнения

`tests/test_access_calendar.py` использует суточный analytical circular orbit
с явно равномерно вращающейся Землёй. Closed-form crossing times вычисляются
отдельно от native acquisition event search. Проверяются число/границы окон,
total budgets, nonfinite/strict inputs, detachment, opt-in serialization,
causal equality при скрытом будущем отказе и checkpoint replay.

`examples.modeling.multiorbit_reference` сравнивает реальный provider выбранной
native scene с независимым решением круговой двухтельной задачи:

\[
n=\sqrt{\mu/r_0^3},\qquad
r(t)=r_0\cos(nt)+\frac{v_0}{n}\sin(nt).
\]

Отдельно построены WGS84 ground point и margin/root calculation. EOP/epoch/
ERFA frame context общий, что явно ограничивает независимость. Текущий
контроль дал max position error около 0.01994 м и max window boundary error
около 0.00108 с при допусках 1 м / 0.01 с. Это не проверка J2/drag/SRP,
рефракции, ресурса батареи, imagery или flight telemetry.

Отдельный суточный **forecast-only** контроль дал 14 окон на каждую из пяти
целей и станцию; max position error около 0.01988 м. Это календарь на 86400 с,
не исполненная суточная миссия. Эти два вида квалификации не объединяются.

## Локальные команды

```bash
python -m examples.modeling.multiorbit_monitoring_study \
  --output artifacts/my-multiorbit-study
python -m examples.modeling.multiorbit_reference \
  --case artifacts/my-multiorbit-study/radiator-upgrade-case.json \
  --output artifacts/my-multiorbit-reference.json
python -m pytest tests/test_access_calendar.py tests/test_adaptive_fleet.py \
  tests/test_revisit.py tests/test_compact_transport.py -q
python -m examples.modeling.coast_report_parity \
  --case artifacts/my-multiorbit-study/radiator-upgrade-case.json \
  --output artifacts/my-coast-parity
```

Study объявляет синтетическую однокамерную экваториальную сцену с центральной
гравитацией, тремя окнами вокруг последовательных пролётов и общим временем
более двух номинальных орбитальных периодов. Батарея 1000 Wh, rate limit
90 deg/s и cadence 30 s объявлены входными допущениями, не аппаратной калибровкой.
Для этого горизонта явно зарезервированы 200000 RF intervals и 10000000
thermal derivative evaluations; шаги интеграции, допуски и тепловые параметры
не изменены. Исходный short-scene budget в 1000000 thermal evaluations
длительный coast отклонил транзакционно; этот диагностический неуспех сохранён.
Compiler не переставляет аппараты или цели. Отдельный `patch-budget` control
не даёт старому продукту автоматически выполнить новый revisit.
Длительная native execution и несколько replay могут занимать десятки минут;
это не throughput qualification для массового RL.

Профили `thermal-limited` (прежнее имя `monitoring`) и `radiator-upgrade`
различаются только двумя входными thermal parameters: площадь излучения
радиатора 0.02 → 0.2 м² и проводимость hull–radiator 0.2 → 1.0 W/K.
Параметры заданы **до** запуска; агент не меняет конструкцию в полёте.
Орбита, цели, sensors, budgets, thresholds и шаги расчёта совпадают.
Это counterfactual lumped thermal profile, не CAD/material/mass/cost validation.
В унаследованном synthetic profile cold limits равны техническим defaults
1/2 K; практически проверяются hot constraints. В radiator variant публичная
итоговая температура около 248.25 K. Этот результат нельзя выдавать за
пригодность реальной электроники при низкой температуре. Нужны declared
рабочие диапазоны конкретных узлов, heaters и их native power accounting;
hot-only положительный control не закрывает такую квалификацию.

Исходный thermal-limited control: первое окно выполнено на 9 с; второе
провалено на 6351.38785 с, всего 150 решений без tool errors и без call-budget
exhaustion. Перед дедлайном public temperature ≈365.65 K, safe=1, новая съёмка
не материализована. Это физический отрицательный исход, не ошибка календаря
и не доказательство оптимальности baseline. Третье окно после строгого
провала второго не исполнялось. Нельзя описывать этот control как успешно
выполненную трёхпролётную миссию или SFT demonstration.

Radiator variant в исходном исполнении выполнил все три окна на 9.0,
6243.38785 и 12493.77571 с: по 100% geometric destination-ACK coverage,
три новые capture chains, 64 решения без исчерпания бюджета. Это более
3 ч 28 мин непрерывного native времени. Метка успеха относится только к
объявленным synthetic/hot-limit условиям выше; независимый native replay
фиксируется отдельно в acceptance receipt.

`--accept-baseline-outcome` сохраняет фактический terminal outcome для
исследовательского запуска; не меняет success label или SFT eligibility.
Без флага CLI проверяет ожидаемые исходы и сигнализирует о несовпадении;
новая версия CLI сначала сохраняет и проверяет bundle, затем поднимает ошибку.
Сохранение всегда выполняет один полный native replay. По умолчанию после
записи проверяются canonical hashes и полнота файлов на диске; флаг
`--native-readback` дополнительно повторяет всё native исполнение из bundle.
Он может существенно увеличить время запуска. Неуспех не становится
успехом ни при одном варианте проверки.

Browser helper поддерживает `--fleet --calendar`, локальный `--base-url` и
`--browser-executable`. Он проверяет календарь до исполнения, успешный и
отказавший флот, mobile layout, download и native replay training rows.
Никаких внешних tiles, inference, обучения или CI эти команды не требуют.

Итоговая локальная regression scope: 337 passed, включая 8 новых calendar и
5 новых transaction/report tests, без skipped/deselected в выбранных восьми
test modules. 13 предупреждений Gym относятся к существующему Box space с
совпадающими границами. Это не full-suite
репозитория. Browser прошёл оба fleet controls, без page errors, внешних
запросов и mobile overflow; скачанные training rows прошли native replay.
Offline wheel прошёл полную короткую fleet/calendar миссию и bundle readback,
417 package modules и четыре UI asset совпали с checkout.
Отдельно прошли ещё 23 Workbench/API tests: всего 360 tests в десяти
выбранных modules, двумя непересекающимися запусками.

## Скорость coast без изменения физики

Профиль выявил многократные deep copies RF history и построение полного
отчёта на каждом внутреннем tick. Native adapter теперь пропускает только
игнорируемое материализованное представление отчёта; внешние отчёты и
operation audit сохранены. Public `mission.step()` по умолчанию продолжает
возвращать полный report. RF rollback глубоко сохраняет live state, а
append-only `intervals`/`transitions` откатывает усечением до исходной длины.
Исторические строки в этих двух списках native RF не изменяет.

В paired 60-секундном coast на одном текущем коде materialized-report и
report-free режимы дали полностью одинаковые observation/report/commands.
Один локальный замер: примерно 2.57 против 1.12 wall seconds, то есть 2.29×.
Это единичный замер внутреннего report path, не статистическая оценка всей
платформы. Между версиями code-bound provenance hashes меняются по контракту;
полная parity проверена внутри одной версии. Тесты отдельно проверяют ошибку
после RF append, ошибку report projection и отсутствие частичных изменений.
Повторяемый CLI `coast_report_parity` сравнивает два fork одного native state
и сохраняет оба полных результата. Дополнительный локальный запуск дал
2.62/1.21 с (2.16×), снова с полным равенством observation/report/commands.

Итоговая фиксация проверок и hashes:
[ACCESS_CALENDAR_V1.json](acceptance/ACCESS_CALENDAR_V1.json).
Thermal-limited record прочитан с диска и проверен одним полным native replay,
экспортирован только RL. Radiator bundle прошёл полный native replay при
экспорте и canonical disk/file-coverage/record-identity проверку; отдельный
второй native replay для него не засчитывается. Browser/wheel short bundles
прошли также полный native replay после чтения с диска.

## Дальнейшая квалификация

Qualification records из checkout имеют историческую editable metadata
`space-env==0.24.0`; собранный wheel — `0.134.0`. При совпадении всех 417
source modules это разные environment bindings: их source-bound records
не смешиваются. CLI создаёт новые записи под установленным окружением;
исторический replay требует исходных версий кода и зависимостей. Единая
release/environment metadata остаётся отдельной задачей упаковки.

До закрытия всего A1 остаются разные LEO/SSO профили, несколько stations в
едином adaptive objective, измерения 24–72 ч и resource/thermal cycling,
независимые frame/access references и масштабирование episodes. Календарь
не добавляет ISL к adaptive fleet, remote processing, dynamic demand или
распределённые observations — это следующие блоки A2–B4.

Перед расширением на массовые длинные episodes нужны rolling forecast
horizons и объединение близких календарных границ; event-driven operator
wait вместо частых пустых решений; асинхронные server jobs и быстрые
portable checkpoints вместо полного replay при каждом restart. Cold operating
limits/heaters и sensor/hardware calibration должны входить в отдельные
declared profiles. Текущий локальный Workbench обновляет страницу на границах
шагов; длинный native advance может надолго занимать один HTTP request.
