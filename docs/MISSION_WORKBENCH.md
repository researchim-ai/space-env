# Mission Workbench: миссия от заявки до обучающего эпизода

Обновление: [свободный выбор камер](MISSION_ALLOCATION.md) добавляет четыре
allocation-профиля и таблицу native assignments. Описанные ниже четыре
исходных EO-профиля и их историческая квалификация сохраняют прежний смысл.
Теперь presets всего восемь; у allocation собственные defaults 60/12.

[Географические миссии](GEOGRAPHIC_WORKBENCH.md) дополнительно загружаются
из case или пользовательских входов, показывают AOI в локальной проекции
и поддерживают verified terminal SFT/RL download. Ограничения исходных
EO-пресетов ниже не означают запрет этого отдельного режима импорта.

Этот блок связывает существующие физический runtime, каталог действий,
публичную baseline-политику, JSON tools и проверяемый экспорт в один рабочий
процесс. Вместо отдельных исследовательских скриптов можно создать миссию,
наблюдать её исполнение, получить результат и подготовить данные агента.

Это **одна конструктивная EO-миссия с четырьмя вариантами условий**, а не
четыре новых физических класса миссий и не произвольный генератор группировок.
В ней пять аппаратов: камеры A/B и ретрансляторы R/S/T. Геометрии, оборудование
и допустимые назначения заданы шаблоном. Агент выбирает команды и маршруты
из каталога; свободная оптимизация назначения любого запроса любому аппарату
в этом интерфейсе пока не реализована.

## Что происходит в миссии

Сначала нужно выполнить три исходные заявки. Затем поступают две новые:
аппараты снимают целевые области, обрабатывают raw products, передают готовые
продукты по межспутниковым каналам и доставляют их на наземную станцию.
Наземный приёмник имеет общий ограниченный ресурс. В миссии действуют
публичные дедлайны, энергопотребление, память, pointing masks, RF admission,
подтверждение custody и native ground delivery. Фазы продолжаются на одном
runtime без сброса ресурсов и созданных продуктов.

Варианты:

- `nominal`: доступен короткий путь A → R → S → Земля.
- `detour`: канал R → S недоступен, нужен обход A → R → T → S → Земля.
- `recovery`: обход недоступен, прямой канал появляется позднее; агент
  должен дождаться восстановления, сохранив созданный продукт.
- `blocked`: оба продолжения недоступны; неуспех сохраняется, а не
  объявляется успешным после одной межспутниковой передачи.

Для B используется собственный путь через S. В шаблоне также есть новые
заявки и остановка/восстановление наземной станции. Релиз заявок,
текущее состояние каналов и уже произошедшие события становятся видимы
причинно. Момент будущего восстановления не передаётся baseline-политике.

Орбиты и ресурсные модели берутся из native `detour_campaign` / `relay_campaign`;
в workflow нет параллельного упрощённого «игрушечного» исполнителя.
Съёмка создаёт продукт с моделируемыми признаками/объёмом и проверкой
доступности/pointing, а не реальные изображения поверхности.
Синтетические возможности съёмки конструктивно размещены под заданным
boresight. Это ограничение генератора задач, не свидетельство общего
планирования по произвольным реальным клиентским заявкам.

## Быстрый запуск

Из установленного проекта с reference dependencies:

```bash
python -m space_env.industrial.workbench presets
python -m space_env.industrial.workbench run --profile detour \
  --output artifacts/my-mission
python -m space_env.industrial.workbench verify artifacts/my-mission
```

В wheel доступен также entry point `space-env-workbench` с теми же командами.
Директория output должна быть новой: существующие результаты не заменяются.
Экспорт и verify выполняют native replay и могут занимать заметное время.

Для настроек можно передать JSON через `--spec`:

```json
{
  "profile": "recovery",
  "horizon_sec": 120,
  "release_sec": 30,
  "seed": 0,
  "max_calls": 256
}
```

Горизонт ограничен 120–600 с; новая волна должна оставлять более 30 с
до конца. Бюджет — 1–512 tool calls. Seed задаёт native seed, но сам по
себе не рандомизирует геометрию; не следует выдавать смену seed за новые
независимые физические миссии. `--policy wait` запускает контроль без команд.

## Экран исполнения

```bash
python -c 'from space_env.api.server import serve; serve(host="127.0.0.1", port=8893)'
```

Откройте [Mission Workbench](http://127.0.0.1:8893/mission-workflows).
Ссылка есть также в заголовке существующего Mission Control.

На одной странице доступны настройка миссии, один шаг или автоматическое
исполнение baseline, часы/revision, список уже наблюдаемых заявок,
SOC/память аппаратов, подтверждённые custody paths, доступные действия,
журнал фактически выбранных команд и итог. Автозапуск можно приостановить:
это прекращает следующие запросы управления, а не прерывает уже выполняемый
HTTP-шаг. Никаких будущих событий в журнале заранее нет.

После окончания можно скачать `{"record": ..., "report": ...}`.
Это trainer-side audit record, **не SFT JSONL** и не observation для агента.
Подготовить bundle из скачанного объекта можно так:

```python
import json
from space_env.industrial.workbench import save_mission

download = json.load(open("space-env-mission-episode.json"))
save_mission(download["record"], "artifacts/downloaded-mission")
```

UI не выдаёт baseline за LLM. Это детерминированная публичная эвристика
перепланирования следующего действия по наблюдениям; она не строит
сертифицированный глобально оптимальный план на весь горизонт.

## Python API и внешний агент

```python
from space_env.industrial.workbench import MissionWorkbench, save_mission

workbench = MissionWorkbench({"profile": "detour"})
while not workbench.observe()["done"]:
    public = workbench.observe()
    workbench.baseline_step(public["observation"]["revision"])
save_mission(workbench.record(), "artifacts/python-mission")
```

Для собственного агента вызывайте `step(call_id, arguments,
owner="external_llm")`, где arguments содержит `expected_revision`,
`idempotency_key` и `action`. `public["tool"]` объявляет schema этого
действия. Другие допустимые owner — `human` и `scripted_public`.
После первого вызова owner не меняется: нельзя приписывать baseline
демонстрацию LLM. `inference_attested` и `training_attested` остаются false;
обёртка не делает запросов к моделям и не подтверждает их внешнее исполнение.

Пример одного ручного действия:

```python
workbench = MissionWorkbench({"profile": "detour"})
public = workbench.observe()
revision = public["observation"]["revision"]
workbench.step("decision-1", {
    "expected_revision": revision,
    "idempotency_key": "decision-1",
    "action": {"choices": {"@central": ["wait"]}, "advance_sec": 1.0},
}, owner="human")
```

Повтор **того же** call_id с тем же полным envelope и owner возвращает
сохранённый ответ, не исполняя команду второй раз. Изменённый envelope
отклоняется. Неверные tool calls учитываются бюджетом эпизода, но не
продвигают модельное время; исчерпание бюджета не превращается в успех.

## HTTP API

Все маршруты находятся под `/api/mission-workflows`:

- `GET /api/mission-workflows` — каталог presets и область применимости.
- `POST /api/mission-workflows` — создание с
  `{"creation_key":"unique-key","specification":{"profile":"detour"}}`.
- `POST /api/mission-workflows/geographic` — импорт case или четырёх inputs;
  [контракт](GEOGRAPHIC_WORKBENCH.md).
- `GET /api/mission-workflows/{id}/training` — terminal replay-verified RL
  и eligible SFT rows; до завершения 409, повтор возвращает копию кэша.
- `GET /api/mission-workflows/{id}` — только public view, brief, contract
  и tool schema; без initial checkpoint, future configuration и phase goals.
- `POST /api/mission-workflows/{id}/baseline-step` — один шаг с
  `{"expected_revision":0}`. При потерянном ответе сначала перечитайте GET:
  повтор со старой revision не исполняет следующий шаг.
- `POST /api/mission-workflows/{id}/step` — `{"call_id":...,"arguments":...}`;
  ручной оператор с provenance `human`, без скрытого смешивания с baseline.
- `GET /api/mission-workflows/{id}/episode` — trainer record и итог,
  только после окончания эпизода, включая окончание по бюджету.
- `POST /api/mission-workflows/{id}/close` с `{}` — освобождение сессии.

Повтор creation_key с тем же телом возвращает ту же сессию; изменённое
тело/route — конфликт. Максимум восемь сессий, тело запросов до 128 KiB,
кроме geographic create: до 2 MiB.
У клиента нет параметра для произвольной записи файлов сервером.
Реестр in-memory и сериализует операции: это локальный рабочий инструмент,
не распределённый multi-tenant backend с аутентификацией и persistence.
Перезапуск уничтожает несохранённые сессии; закрытие тоже удаляет retry cache.

Trainer route не входит в schema инструмента агента. HTTP-сервис рассчитан
на доверенный локальный операторский доступ; это не security isolation
для произвольного недоверенного клиента. Audit record содержит
privileged initial configuration, в том числе при раннем окончании бюджета.

## Что записывается и как проверяется

Bundle содержит:

- `episode.json`: исходная конфигурация, checkpoints, причинные tool messages,
  все решения/ошибки, награды, native метрики и явная provenance.
- `timeline.json`: только наблюдения, изменения заявок, произошедшие события,
  выполненные actions и подтверждённые custody paths.
- `report.json`: native outcome, завершённые заявки/фазы, call budget,
  сетевой и энергетический accounting.
- `rl.jsonl`: один replay-verified episodic RL sample; неуспехи сохраняются.
- `sft.jsonl`: только успешная train-демонстрация без отвергнутых решений.
- `manifest.json`: полнота, семантические hashes JSON и связь с эпизодом.

Manifest записывается последним. При ошибке export может остаться неполная
директория без manifest: verify её не принимает. Verify повторяет native
episode, заново выводит timeline/report и SFT/RL rows, а не только проверяет
поставленные рядом hashes. Дополнительный SFT для неуспеха, подменённые
награды, public timeline и изменённый набор файлов отклоняются даже после
пересчёта manifest. Источники/environment привязаны к episode; исторические
результаты не перепривязываются к новой версии кода.

## Чему здесь можно учить агента

Принимать новые заявки, выбирать следующую стадию обработки, распределять
время общих ресурсов, выбирать доступный ISL-путь, ждать восстановления
связи с сохранением продукта, отличать передачу custody от доставки клиенту,
укладываться в дедлайны и распознавать недостижение цели. Обучающие данные
содержат причинные решения через tools, а не выдуманное объяснение мыслей.

Рабочий процесс пока не включает произвольные новые спутники, свободное
назначение камер, универсальное редактирование фаз и внешних задач,
замкнутый ADCS/GNC для всех аппаратов или обучение модели. Это следующие
расширения общего mission product, а не скрыто готовые возможности.

Следующие крупные блоки: расширяемая mission specification с явными
capability contracts; свободное назначение исполнителей; новые заявки,
отмена и reprioritization в общем planner; persistent sessions; независимые
геометрии и held-out benchmark с реальной LLM и контролями. Достоверность
физики и flight calibration оцениваются отдельно от успеха workflow.

## Проверенные сквозные результаты

На default horizon 120 с и release 30 с сохранено пять train episodes:

- Nominal reactive: **5/5 заявок**, 54 решения, все три фазы выполнены.
- Detour reactive: **5/5**, 55 решений; подтверждённый путь продукта A
  действительно A → R → T → S, а не подмена наземной доставки custody.
- Recovery reactive: **5/5**, 54 решения; A передаёт продукт после
  восстановления канала, без сброса продукта и ресурсов между фазами.
- Blocked reactive: **4/5**, 55 решений, native mission success = false.
  Успешно доставленные продукты B и первой волны не теряются из итога.
- Nominal wait: **0/3 уже наблюдавшихся заявок**, 2 решения; первая
  фаза не выполнена, миссия завершилась раньше появления второй волны.

Получены **5 RL rows и 3 SFT rows**. Оба неуспеха не включены в SFT.
Для каждого bundle выполнен native replay и повторная проверка экспорта;
выбор каждого baseline-действия также заново выведен из public observation.
Это пять скриптовых демонстраций, не обученная модель и не набор различных
независимых геометрий. Награды наследуются от native campaign/phase shaping;
отдельный workflow-level штраф за исчерпание call budget не добавлен.
RL-потребитель должен учитывать `call_budget_exhausted` и native outcome,
не приравнивая положительный промежуточный return к успеху всей миссии.

Chromium проверил создание, пошаговое/автоматическое исполнение, 5/5
доставок и скачивание trainer record. Браузерный detour episode **полностью
совпал с CLI episode**, включая sha256: веб-страница использует тот же
runtime, а не отдельную визуальную симуляцию. Проверены desktop/mobile
layout и отсутствие JavaScript errors. В установленной wheel отдельно
проверены CLI presets, HTML/JS routes, короткий budget-failure bundle,
его replay и отсутствие SFT для неуспеха.

Проверено **116 выбранных регрессионных тестов**, включая 23 новых.
Основной sandbox run: 115 passed, один HTTP-тест не смог создать сокет
из-за ограничения среды (`PermissionError`). Тот же тест отдельно прошёл
с доступом к loopback; код для его прохождения не менялся. Оба JUnit
отчёта сохранены. Ruff, JavaScript syntax check и `git diff --check` прошли.
В wheel сверены 418 package `.py/.json` файлов и все четыре изменённых
UI assets. Metadata editable установки `0.24.0` и wheel `0.134.0`
сохранены отдельно; checkpoints между ними не перепривязывались.

Raw bundles, browser screenshots, wheel и отчёты находятся локально в
ignored `artifacts/mission-workbench-20261120`. Измеренная сводка и hashes:
`docs/acceptance/MISSION_WORKBENCH_V1.json`. CI, commit и push не выполнялись.
