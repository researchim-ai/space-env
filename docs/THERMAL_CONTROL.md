# Тепловой режим, обогрев и восстановление

26 ноября 2026. Opt-in мост подключает существующее native thermal ядро
к adaptive geographic/fleet missions, Workbench и SFT/RL. Это подэтап A1,
не новая независимая физика нагревателей и не калибровка реального КА.

## Конфигурация

Рядом с `mission`, `access_calendar`, `revisit` в adaptive specification:

```json
{"thermal_control": {"allow_recovery": true}}
```

Для каждой управляемой камеры нужна native thermal network. Для каждого
узла в исходной scene явно задаются `cold_trip_k`, `cold_resume_k`,
`resume_k`, `trip_k`. Native schema проверяет порядок:

\[
T_{cold,trip}<T_{cold,resume}<T_{hot,resume}<T_{hot,trip}.
\]

Это авторские параметры; наличие полей не подтверждает datasheet или flight
происхождение. `model_id` и `parameter_status` публикуются явно. Без opt-in
сохраняются прежние v1 case seals; отсутствующее поле опускается из
сериализации. Исторические calendar-only cases также не переписываются.

## Публичное наблюдение

`observation.thermal.actors[actor]` содержит:

- По каждому узлу: температуру K, cold/hot limits и hysteresis, попадание в
  trip/recovery ranges, запрос термостата, rated/actual heater power W,
  приоритет, накопленную heater DC energy J и balance error.
- Текущие SOC, heater reserve, recovery SOC, peak load, safe reasons и faults.
- `recovery_conditions_met` отдельно от `recovery_permitted`: отключённое
  автором действие не скрывает факт прогрева.

Это идеальная текущая native-телеметрия модели, не noisy thermistor estimator.
Будущие события и скрытый event driver не публикуются. Возвращаются копии.
Один тёплый узел не разрешает восстановление, пока другой остаётся холодным.
Compact transport сохраняет revision/hash-bound reference на `thermal`,
включая fallback 4 KiB; detail reads не продвигают физическое время.
Metrics, report и timeline сохраняют ту же публичную проекцию.

## Запрос восстановления

Пример при `control.default_decision_sec == 1.0`:

```json
{"choices": {"@central": ["wait"]}, "advance_sec": 1.0, "recover_actor": "a"}
```

Recovery требует wait без других команд/новой заявки, управляемого actor и
`recovery_permitted=true`. Проверяются отсутствие faults, достаточный SOC и
температуры **всех** узлов в recovery intervals. Разрешены только thermal/SOC
latches; операторскую изоляцию это действие не снимает.

Вызывается native `spacecraft_recover`, который повторно проверяет условия.
Действие не задаёт температуру, не ремонтирует faults, не меняет лимиты,
батарею или нагреватели. Прогрев идёт через native advance. Требуется один
штатный decision tick; публичные границы окна/дедлайн могут сократить actual
elapsed time. Нулевого шага нет.

Recovery, advance, heater energy и projection находятся в одном candidate
fork. Ошибка после события/при projection откатывает весь шаг. Idempotency и
checkpoint replay используют DecisionSession, без параллельного ledger.

## Физика и энергия

Переиспользуется lumped thermal network с проводимостью, теплоёмкостями,
внутренним теплом, sampled Sun/Earth environment и radiation loss:

\[
C_i(T_i)\dot T_i=Q_i^{int}+Q_i^{env}+P_i^{heater}
+\sum_jG_{ij}(T_j-T_i)-\epsilon_i\sigma A_i(T_i^4-T_{space}^4)
-G_{bath,i}(T_i-T_{bath,i}).
\]

Запрос термостата не равен выделению мощности. Native controller учитывает
SOC reserve, bus faults, peak load и приоритеты. Нагреватели расходуют энергию
той же батареи, что payload, CPU, ADCS и радио. Выход из защиты не обнуляет
накопленную энергию и не перескакивает к «комнатной температуре».

Matched prefix на 5 с потребляет 200 J heater DC. Разница энергии батареи
между enabled/disabled heaters при одинаковых времени, baseload и нулевой
PV generation:

\[
\Delta E_{battery}=200/(3600\cdot0.9)=0.0617284\;Wh.
\]

Это проверка изолированного prefix, не сравнение целых миссий с разным временем.
Дополнительно проверяются node/total balances, monotonic heater energy,
peak allocation и непрерывность температур при recovery.

## Сквозные controls

Study объявляет одну камеру, два критических thermal lumps, горизонт 45 с.
Cold cases начинаются с 244 K; cold trip/resume 245/250 K, hot resume/trip
275/285 K; thermostat on/off 255/260 K. Нагреватели по 20 W, обычный power
ceiling 100 W, heater reserve 10% SOC. Есть radiation и sampled Earth/Sun flux,
принудительной установки температуры нет.

Теплоёмкости 20/10 J/K — компактные synthetic test assumptions, не связь с
массой всего аппарата. Времена не прогнозируют реальный прибор. Acceptance —
geometric coverage, native CPU и destination ACK; radiometry/quality здесь
не квалифицируются. Орбита и hardware не меняются в ходе исполнения.

- `heated`: прогрев, один recovery, доставка на 14 с, heater DC 344 J;
  RL и SFT.
- `priority-limited`: ceiling 30 W, peak heaters 20 W, последовательные
  grants, hull/camera energies 218/152 J. Доставка на 32 с; RL и SFT.
  Камера сначала не получает мощность, затем включается её нагреватель;
  теплопроводность узлов сохраняется.
- `unheated`: нет нагревателей, camera не достигает recovery range до
  дедлайна; RL без SFT.
- `reserve`: начальный SOC 8%, запрос есть, heater grant/energy нулевые;
  RL без SFT.
- `no-recovery`: прогрев происходит, но действие выхода из latched safe
  mode отключено профилем; RL без SFT.
- `overheated`: начальные 292 K выше hot trip, recovery conditions не
  выполнены, продукты не создаются; RL без SFT.

Отрицательные outcomes сохранены. Это controls заданной модели и политики,
не доказательство невозможности любой реальной миссии. Baseline — scripted
public policy; LLM inference/обучение не запускаются.

## Workbench и локальное воспроизведение

Панель «Температуры и обогрев» показывает отдельные узлы, диапазоны,
фактическую мощность, запросы, пороги SOC и затраченную энергию. В журнале
recovery выделен отдельно от wait. Baseline работает через тот же API;
ручного обхода native protection и команды «выставить температуру» нет.

```bash
python -m examples.modeling.thermal_recovery_study \
  --output artifacts/my-thermal-study
python -m pytest tests/test_thermal_control.py tests/test_thermal_network.py -q
python -m examples.modeling.thermal_control_ui --help
```

Output directory должен быть новым. Browser helper требует локальный
Workbench/Chromium и принимает `--base-url`, `--browser-executable`.
Terminal export выполняет native replay. SFT требует успешной error-free
миссии; неуспех сохраняется в RL. Raw trainer checkpoint нельзя подмешивать
в сообщения модели вместо предназначенных для обучения rows.

Qualification: 190 regression tests плюс отдельный privacy test, 191 уникальная
проверка в девяти выбранных modules, включая 20 новых thermal control tests.
Это не full repository suite и не CI. Проверены browser/mobile, offline wheel,
шесть native controls и независимый disk replay с другим PYTHONHASHSEED.
Hashes и результаты: [THERMAL_CONTROL_V1.json](acceptance/THERMAL_CONTROL_V1.json).

Исторические source-bound episodes не переписываются. Checkout metadata
0.24.0 и wheel 0.134.0 квалифицируются отдельно, без смешивания их records.

## Оставшаяся квалификация

Нужны реальные datasheet/flight-derived параметры, датчики с noise/latency,
actuator failures и согласование material/mass/geometry. Короткий control не
квалифицирует длительные cold/hot orbital cycles, heaters на 24–72 ч,
аварийные coast attitudes, per-component isolation или optimal planning.
Event-driven waiting, быстрый restart и ISL/ground replanning остаются далее.
