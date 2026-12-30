# C02-A: договорная оценка результатов миссии

Ниже описан исходный профиль. С 23 декабря 2026 добавлены опциональные
условия `cancellation="waive"` и `usage_rates`. Их расчёт и отдельное поле
`after_usage_minor` описаны в [инструкции пилота](OFFLINE_TASKING_PILOT.md).

7 декабря 2026. Поддерживаемый профиль: plain geographic optical tasking C01.
Модуль `space_env.industrial.tasking_economics` считает экономический сценарий
по полному source-bound replay эпизода. Это не бухгалтерия провайдера и не
подтверждение рентабельности реального оператора.

## Пользовательское решение

Инженер оператора сравнивает планировщики на одних заявках и ограничениях:
какие заказы доставлены пригодными в срок, какие сорваны, что осталось
неурегулированным и как результат оценивается по явным условиям договора.
Изменение тарифов не требует повторного исполнения политики; каждый расчёт
всё равно повторяет native verification, чтобы не доверять редактируемому report.

Текущий агент не получает денежные условия. Это evaluator-only сравнение
политик по одинаковому публичному наблюдению, а не обучение экономически
информированного агента. Публикация разрешённой части контракта агенту требует
отдельного versioned observation contract.

## Вход и строгая привязка

- `TaskingContract`: ID, версия, SHA geographic case, provenance `synthetic`
  или `caller-supplied`, описание, currency label и показатель minor unit.
- Ровно одна строка на каждый request ID: целочисленная плата за своевременную
  пригодную доставку и фиксированный service credit за невыполнение к deadline.
  Пропущенные, посторонние и повторные request IDs отклоняются.
- Опциональная цена потреблённой энергии — ограниченная десятичная строка
  minor units / Wh. Float, NaN, экспоненциальная запись и отрицательные цены
  отклоняются. Неизвестный тариф — `null`; бесплатный ресурс — явный `"0"`.
- Неподдерживаемые поля, в том числе reservation/cancellation fees, не игнорируются.
  Currency — метка сценария, не проверка ISO-реестра и не валютная конвертация.
  Деньги не складываются между разными контрактами или валютами автоматически.

Проверяются compile replay geographic case, optical quality, точная конфигурация
initial campaign после нормализации, declared max_calls и полный native episode
replay. Переданные inputs копируются. Prefix живого эпизода не принимается.
Настоящий законченный эпизод от другой задачи не является доказательством
для данного договора. Подделанная метрика с пересчитанной внешней SHA тоже
отклоняется replay.

## Правила расчёта

Для каждого заказа используется существующая C01 метрика `on_time_usable`:
native completed, реальное время destination delivery, release/deadline и
доставленная пригодная площадь с заданным quality criterion.

1. `delivered_on_time`: начисляется delivery fee, service credit равен нулю.
2. `missed_deadline`: эпизод закончен, текущее native время достигло deadline,
   своевременная пригодная доставка отсутствует; fee равен нулю, начисляется
   объявленный фиксированный service credit.
3. `pending_deadline`: эпизод закончен до deadline, например по бюджету агента.
   Fee и credit остаются `null`. Нельзя выдать отсутствие дальнейшего исполнения
   за уже наступивший штраф или нулевую итоговую стоимость.

Это специально простой договор: поздняя доставка не получает fee, частичная
площадь ниже порога не оплачивается пропорционально, service credit не является
возвратом ранее оплаченного счета. Налоги, авансы, acceptance disputes, отмены
и составные SLA не реализованы. При cancellation settlement отклоняется.

Для каждого объявленного аппарата берётся cumulative
`metrics.resource_accounting.energy.<actor>.consumed_wh`. Учитываются и камеры,
и простаивающие аппараты — это цена всей выполненной симуляции, без выдуманного
распределения общих расходов между заказами. Missing meter или missing tariff
не превращаются в бесплатную работу.

Цена умножается через Decimal с precision 60; результат округляется вверх до
целой minor unit один раз на аппарат за весь эпизод. Это условие данного
сценария, а не правило реального провайдера. Native Wh — float-счётчик surrogate
физики; Decimal делает детерминированным денежное округление, но не повышает
физическую точность счётчика.

`modeled_contribution_minor = delivery_fees - service_credits - energy_cost`.
Этот показатель доступен только при settled orders и известной цене всех
измеренных energy meters. `full_operating_profit_minor` всегда `null`:
ground reservations/contacts, processing/storage, аппараты/запуск, персонал,
интеграция и inference перечислены как исключённые затраты. Нет automatic ranking
или объявления лучшей политики на основании неполной contribution.

## Аудит и восстановление

Каждая строка имеет стабильный ID; order entry содержит native evidence,
energy entry — actor и путь счётчика. Ledger связан с case SHA, полным record SHA,
contract SHA и source manifest, затем sealed собственной SHA. SHA обеспечивает
внутреннюю целостность, не цифровую подпись клиента.

Ledger — полная cumulative оценка, а не incremental invoice. Повторный расчёт
того же эпизода даёт идентичный ledger; direct и continued эпизоды с идентичным
record тоже дают идентичный ledger. Нельзя суммировать записи для checkpoint,
его продолжения или повторного запуска одного и того же опыта. Дедупликация
хранилища и транзакционный биллинг не реализованы этим SDK.

## Локальный запуск

```bash
python -m examples.modeling.tasking_economics_study --output /tmp/eo-economics
pytest -q tests/test_tasking_economics.py tests/test_tasking_benchmark.py tests/test_tasking_schedule.py
```

Recipe использует C01-B1 fixed schedule: single camera, dual camera, ground outage
и dual cold continuation во время частичной CPU-работы. Тарифы целиком вымышлены:
10000 minor units за заказ, 2500 credit за deadline miss, `100.25` minor/Wh,
currency label USD/exponent 2. Они выбраны для проверки арифметики, а не как
рыночные цены. Resumed case — повторный контроль, не независимый заказ.

Установленный пакет может оценить отдельно сохранённый эпизод:

```bash
python -m space_env.industrial.tasking_economics episode.json case.json contract.json /tmp/eo-ledger
```

Output directory создаётся эксклюзивно, запись `ledger.json` атомарна. JSON CLI
предназначен для доверенных локальных файлов; resource-limited bundle loader и
isolated replay worker существуют отдельно и здесь не объявляются sandbox.

## Что остаётся до коммерческого внедрения

Локальная квалификация 7 декабря: 24 economics tests + 27 existing tasking/
schedule tests, все прошли. Четыре fixed-plan controls дали single 1/2,
dual 2/2, outage 0/2, dual-resumed 2/2. В minor units по вымышленному договору:
single fees 10000 / credits 2500 / energy 12; dual 20000 / 0 / 11;
outage 0 / 5000 / 11. Direct и resumed ledger идентичны целиком, включая SHA.
Wheel `0.134.0` проверен отдельно: 424 source hashes совпали, successful 1/1
episode прошёл bundle readback и contract replay; fees 10000 / energy 8.
Installed episode создан заново в installed environment, исходные records не
переопечатывались под новые sources или версию пакета. Evidence manifest:
[TASKING_ECONOMICS_C02_A_V1.json](acceptance/TASKING_ECONOMICS_C02_A_V1.json).

Следующий workflow-блок C01-B2: новые/отменённые заявки с корректными geographic
lineage, целями и полным denominator. Затем отдельные native contact/processing
meters и явные договорные правила их стоимости (C02-B), offline input adapter
и baseline заказчика (C05), agreed pilot и measured benefit (C06). Актуальные
продуктовые приоритеты: [C01–C06](COMMERCIAL_PRODUCT_PRIORITIES.md).

Публичная документация [Planet Tasking](https://docs.planet.com/develop/apis/tasking/)
подтверждает наличие collection/delivery/SLA workflow, но не наши цены или спрос.
[AWS contact billing](https://docs.aws.amazon.com/ground-station/latest/ug/contacts.billing.html)
содержит отдельные правила контактов и округления: energy meter нельзя выдавать
за его реализацию. Собственные телеметрия, договоры и платный пилот пока отсутствуют.
