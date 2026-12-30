# Адаптивная съёмка группировкой

`adaptive_coverage` поддерживает центральное назначение 2–4 камер на новые
цепочки съёмки, обработки и прямой доставки на Землю. Аппараты работают в
одном native executor: часы, динамика, продукты, энергетика, ориентация и
наземные ресурсы сохраняются при назначениях и отказах. Режим совместим с
[пригодным покрытием](USABLE_COVERAGE.md), [мониторингом](TEMPORAL_REVISIT.md),
[компактным transport](COMPACT_AGENT_TRANSPORT.md) и Workbench.

## Конфигурация и границы

В adaptive specification рядом с `mission` указывается:

```json
{
  "fleet": {
    "max_inflight_per_actor": 1,
    "max_attempts_per_candidate": 2,
    "faults": [
      {"id": "payload-loss", "at_sec": 10.0,
       "actor": "a", "subsystem": "payload", "active": true}
    ]
  }
}
```

`mission.cameras` перечисляет 2–4 существующие камеры, каждая с native
sensor и footprint payload. Орбиты, bus и operations предоставляет
вызывающая сторона. Компилятор не добавляет спутники и не меняет их орбиты
для достижения цели. Gateways здесь не поддерживаются: обработка локальная,
доставка прямая. Без `fleet` сохраняется прежний режим одной камеры;
отсутствующее поле опускается при сериализации для старых case seals.

Лимиты: 1–2 незавершённые цепочки на камеру, 1–4 попытки candidate в текущем
окне/области, до 16 закрытых fault events. Сохраняются бюджеты до 64 candidates,
16 patches, 8 revisit окон, 512 model calls. Это bounded постановка, не
квалификация произвольного размера группировки или многосуточной миссии.

## Назначение, ownership и одновременное исполнение

Новая заявка требует явного `request_actor` вместе с `request_gap`:

```json
{"request_gap": "<id из текущего proposals>", "request_actor": "b"}
```

Остальные поля tool envelope берутся из актуального контракта сессии.
Selector нельзя передавать отдельно или использовать в single-camera режиме.
Публичные `actor_options` проверяют текущие health, лимит цепочек и native
pointing geometry. Это текущая допустимость, не прогноз качества или доставки.

Создание цепочки резервирует actor и фиксирует singleton `eligible_actors`.
Native owner появляется при admission съёмки; до этого `native_actor=null`.
UI различает резерв и подтверждённое назначение. Raw, processing job и final
остаются на этом аппарате: перепланирование не переносит сырой продукт.

Совместный шаг допускает до одного intent на камеру. Операции действительно
могут пересекаться во времени. Wait используется отдельно; отмены применяются
перед batch submit внутри candidate fork. Конфликт, отказ admission или ошибка
projection откатывают весь шаг: команды, ресурсы, продукты, patches, fault
cursor, окно и revision. Проверяются также повтор ID, конфликт actor и mixed wait.

Ground admission консервативно учитывает текущие station bookings,
accepted/running downlinks и новых пользователей. Outage или превышение
числа терминалов отклоняют весь batch. Объёмы, скорость, радиовидимость и
ACK определяет native RF executor; контроллер не заменяет его своей моделью.

## Покрытие и повтор после отказа

Для исходной AOI `A`, материализованных footprints `F_i` и множества
продуктов `D_w` с destination ACK в текущем окне:

\[
q_w=\frac{\operatorname{area}(A\cap\bigcup_{i\in D_w}F_i)}
              {\operatorname{area}(A)}.
\]

Порог проверяется на union исходной области, не на сумме процентов снимков.
При quality criterion используется пригодная часть footprint отдельно от
геометрической истории. Unknown evidence не даёт пригодного покрытия;
старые продукты не удовлетворяют новое revisit окно.

При acquired residual basis план опирается на acquired evidence здоровых
владельцев плюс уже доставленное покрытие. Неподтверждённый продукт отказавшей
камеры не блокирует новую попытку; исторические acquired/delivered слои при
этом не изменяются. Pending capture блокирует повтор только для своей
области/окна и здорового владельца. Повтор после отказа создаёт новые
request/raw/final/job IDs. Revisit reuse и capture-end cooldown сохраняются,
включая расход попыток на неудачи. Это новая съёмка, а не восстановление
утраченного raw на другом аппарате.

## Причинность событий

Закрытые события могут активировать/снимать faults bus, ADCS, payload, CPU,
radio, propulsion объявленных камер. Время строго до mission deadline,
уникальные ID, сортировка `(at_sec, id)`, fault/recovery чередуются.
События применяет существующий native environment driver с сохранённым cursor.

Будущие события исключены из public contract, observations и model messages.
Даже опубликованная длительность ожидания не раскрывает время будущего
отказа. Реальный шаг может остановиться на закрытой границе; только после
события доступны elapsed time, текущая telemetry и применённый event log.
Replay сохраняет порядок, в том числе при дробных временах. Сценарий и initial
checkpoint — trainer artifacts; их нельзя подмешивать во вход модели.

## Workbench и SFT/RL

На `/mission-workflows` импортируется compiled geographic case. На одной
странице находятся покрытие, пригодные слои, окна, состояние камер, лимиты
цепочек, станция, резервированные и native назначения. Baseline использует
текущее публичное состояние. Это scripted full-public teacher, а не обученная
LLM, оптимальный solver или новый ручной диспетчерский интерфейс.

Compact/full transport и API используют ту же сессию. Terminal export
проверяет native replay, report, timeline и точные training rows. Успешные
error-free demonstrations дают SFT и RL; неудачи сохраняются в RL, без
ложных успешных SFT-примеров. Демонстрации не запускают inference/обучение.

## Локальное воспроизведение

Из корня репозитория с установленными зависимостями:

```bash
python -m examples.modeling.fleet_monitoring_study \
  --profiles monitoring fault-switch capture-fault all-faulted parallel short-exposure \
  --output artifacts/my-fleet-study
python -m examples.modeling.fleet_monitoring_study \
  --profiles cooperative --output artifacts/my-cooperative-study
python -m examples.modeling.usable_coverage_ui --help
```

Output directory должен быть новым. Browser helper имеет `--fleet` и
`--base-url`, требует локальный Workbench и Chromium. Study сохраняет cases,
terminal records, replay-verified bundles и `study.json`. Крупная AOI дороже:
footprint sampling, unions и повторный native replay выполняются полностью.

Controls 24 ноября 2026 используют синтетическую близкую группировку:
орбита B явно повёрнута на 0.00005 rad относительно A во входной scene.
Реальные OSM, снимки, телеметрия не использованы. Результаты:

- `monitoring`: два свежих окна, ACK на 9 и 27 с, работают A и B.
- `fault-switch`: payload A отказывает на 10 с; второе окно выполняет B,
  результат на 27 с. Raw между аппаратами не перемещается.
- `capture-fault`: отказ A во время съёмки, новая цепочка B той же цели,
  доставка на 11 с; неудачная цепочка сохранена.
- `all-faulted`: обе камеры недоступны с начала, провал окна на 10 с,
  без продуктов и искусственного SFT-успеха.
- `parallel`: две области, две native съёмки одновременно с 2 до 6 с,
  один общий ground terminal, обе доставки завершены на 12 с.
- `short-exposure`: объявленные 2 с acquisition вместо 4 с; второе окно
  не набрало покрытие к 32 с. Это неудача baseline, не доказательство
  невозможности другого плана. Физика и quality thresholds не ослаблены.
- `cooperative`: одна большая AOI, три цепочки A/B, 100% геометрической
  ACK union на 28 с. Quality criterion здесь не объявлен; это не результат
  о 100% пригодности снимков.

Точные хеши/проверки: [ADAPTIVE_FLEET_V1.json](acceptance/ADAPTIVE_FLEET_V1.json).
Regression scope: 231 passed, включая 29 fleet tests; пять прежних долгих
legacy-сценариев исключены из этого запуска. Это не full-suite результат.
Browser проверяет fault assignment, negative control, mobile layout,
скачивание/replay без внешних запросов. Offline wheel проверен полной parallel
mission и readback. Отдельный процесс с другим PYTHONHASHSEED повторяет пять
bundles. Сохранение ресурсов и replay — внутренняя согласованность, не
независимая калибровка модели реального аппарата.

## Следующие блоки

Текущий dispatcher центральный, с ideal-current team knowledge. Отдельно
остаются multi-orbit access/pointing comparisons с независимым эталоном;
стоимость и приоритеты пересъёмки; product-aware ISL/ground планирование;
causal delayed/distributed telemetry; raw fusion и execution ownership;
широкий benchmark орбит/сенсоров/станций с сохранением failures и отдельным
LLM inference. Flight calibration и превосходство конкурентов не заявлены.
