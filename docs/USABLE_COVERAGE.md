# Пригодное покрытие и пересъёмка по качеству

Геометрически снятая и доставленная область не обязательно пригодна для
потребителя. Geographic, mosaic и adaptive миссии теперь принимают явное
`quality`-требование и используют существующие native spatial quality evidence.
Модели качества не заменяются коэффициентом «процента облачности» поверх
геометрической площади.

## Контракт миссии

Для optical-сценария в `GeoMissionSpec` (либо `mission` внутри mosaic/adaptive):

```json
{
  "cameras": ["a"],
  "destination": "Ground",
  "deadline_sec": 20.0,
  "min_fraction": 0.95,
  "quality": {
    "kind": "optical",
    "min_sun_elevation_deg": 5.0,
    "max_gsd_m": 10.0
  }
}
```

Scene должна заранее объявлять соответствующий `imaging_model` для каждой
допущенной камеры и собственные spatial cloud masks. Компилятор не выводит
качество сенсора или погоду из OSM-тегов, не подбирает разрешение для успеха
и не перемещает аппараты/цели. Без подходящей модели quality-миссия
отклоняется до исполнения, включая прямой запуск adaptive configuration.

Для SAR критерий содержит `kind: "sar"`,
`max_ground_range_resolution_m`, `max_azimuth_resolution_m`. Optical/SAR
пороги нельзя смешивать. Используются существующие native формулы и admission
ограничения модели, а не optical cloud rules для радара.

Отсутствие `quality` сохраняет прежнюю геометрическую постановку. Поле со
значением `null` не записывается в mission spec: сериализация прежних v1
compiled cases, их ID и seals сохраняется. Исторические **эпизоды** по-прежнему
привязаны к исходному коду; совместимость case не означает replay старого
эпизода на другой версии исходников.

## Геометрия и качество считаются раздельно

Для исходной AOI \(A\), продукта \(p\), его footprint union \(G_p\),
набора immutable evidence \(E_p\) и критерия \(q\):

\[
G_S = A \cap \bigcup_{p\in S}G_p,
\qquad
U_S(q)=\bigcup_{p\in S}\left(A\cap G_p\cap
  \bigcup_{e\in E_p:\,q(e)}R_e\right).
\]

\(R_e\) — опубликованный LAEA-полигон evidence. Покрытие — площадь union,
делённая на площадь **исходной** AOI. Повторы raw/processed/relayed lineage
не суммируются. Качество каждого продукта фильтруется до объединения:
пригодный участок одного продукта не сертифицирует другой продукт.

Для optical evidence требуется `applicable`, `cloud_state == "clear"`,
допустимый GSD и минимальная sampled sun elevation. `cloud` и `unknown`
не дают credit. Для SAR проверяются соответствующие resolution thresholds
и applicability native-модели; optical cloud-state не используется.

`acquired` учитывает исторические материализованные продукты, в том числе
consumed raw. `delivered` дополнительно требует native status `delivered`,
правильную destination и `acknowledged == true`. Это правило действует
**независимо** для геометрического и пригодного покрытия. Статус заявки или
простое наличие продукта не являются ACK.

Public projection проверяет AOI/hash, digest evidence, исходный raw ID,
actor и временные границы source. Evidence из будущего или чужой lineage
отклоняются. Противоречащие копии evidence не объединяются; публичная
агрегация ограничена 100 000 уникальных evidence records на набор продуктов
заявки. Native acquisition/processing budgets действуют отдельно.

## Наблюдения и adaptive controller

Существующие `coverage.requests[id].acquired/delivered` остаются
**геометрическими**. При наличии критерия добавляется:

```text
usable.criterion
usable.acquired.{geometry_m, fraction, remaining_geometry_m, ...}
usable.delivered.{geometry_m, fraction, remaining_geometry_m, ...}
```

У single-request слоя также есть `evidence_records` и `qualifying_records`:
отсутствие evidence отличается от evidence с нулевой пригодной площадью.
`sample_count`/`sources` сохраняют native footprint lineage; это не число
пригодных пикселей. Пригодная площадь и остаток рассчитываются геометрически.
Mosaic groups объединяют пригодные полигоны child requests; общий final
требует одинакового quality-критерия, смешанные критерии отклоняются.

Для adaptive parents:

- `completion_basis: "usable"` явно отличает цель от геометрической.
- Proposals получают `coverage_basis: "usable"` и хеш выбранного остатка.
- Acquired-mode строит заявки по пригодному acquired remainder, с прежним
  fallback на delivered после завершения pending work.
- Delivered-mode ожидает завершения предыдущей цепочки и использует
  пригодный доставленный остаток.
- Parent success требует пригодной **ACK-доставки** до deadline. Частично
  принятый child или доставленный облачный продукт не завершают parent.
- Native child request получает тот же quality-критерий, независимо от
  отдельного `patch_min_fraction`.

Изменение погоды после съёмки не перекрашивает старый продукт: evidence
снимка неизменно. Для новой пригодной площади нужна новая acquisition.
Сохраняются исходный runtime, продукты, clock и resource ledgers. Ошибка
проекции качества при adaptive injection/advance откатывает весь candidate
fork вместе с добавленной заявкой.

Candidate bank по-прежнему конечный и фиксированный; каждый candidate
используется однократно. Поэтому это bounded quality-aware reacquisition,
а не свободное создание целей или многосуточная revisit-оптимизация.

## UI, API, SFT/RL

Workbench показывает обе пары метрик одновременно: геометрическую доставку
и пригодную доставку. Переключатель «Показывать пригодное покрытие по критериям
качества» меняет полигоны и остаток на карте, сохраняя исходные геометрические
показатели. Например, 100% доставленной геометрии может соседствовать с 0%
пригодной доставки. Для обычной геометрической миссии переключатель отключён.

API принимает quality внутри существующего mission spec. Новые слои входят
в полное публичное наблюдение и в компактный transport через summaries/read
references. Будущие masks, trainer report и конфигурация не становятся
дополнительными источниками agent observation.

Replay заново выполняет native acquisition, quality sampling, processing,
ACK и создание adaptive заявок. Verified training messages сохраняют causal
quality layers, критерий и объявленную задачу. RL оставляет неуспехи;
SFT требует успеха эпизода и отсутствия tool errors. Успешная recovery-миссия
может содержать неудачную раннюю съёмку: это часть решения общей задачи.
Шаблонный baseline имеет provenance `scripted_public`; inference/training
в приведённых проверках не запускается.

## Локальное воспроизведение

```bash
python -m pytest tests/test_usable_coverage.py tests/test_usable_missions.py -q
python -m examples.modeling.usable_coverage_study \
  --profiles clear cloud unknown poor-gsd low-sun clearing mosaic-clear \
  --output artifacts/my-usable-study

# Запущенный локальный Workbench, Playwright и Chromium:
python -m examples.modeling.usable_coverage_ui \
  --base-url http://127.0.0.1:8902 --output artifacts/my-usable-ui
```

Итоговые свидетельства: `artifacts/usable-coverage-20261123/final`.
Предварительные прогоны вне `final` относятся к предыдущей редакции кода.
Итоговый manifest: [`acceptance/USABLE_COVERAGE_V1.json`](acceptance/USABLE_COVERAGE_V1.json).

Проверены семь синтетических условий на фиксированных орбитах/географиях:

- Clear: 100% geometric/usable ACK coverage, успех на 6 с.
- Cloud, unknown, слишком строгий GSD или sun threshold: geometric ACK 100%,
  usable ACK 0%, native failure `quality_requirement`, завершение на 20 с.
- Clearing: первая съёмка geometric 100% / usable 0%; вторая native patch
  после изменения synthetic mask; пригодная доставка 100%, успех на 12 с.
- Mosaic-clear: четыре native captures и общий multi-input final;
  geometric/usable ACK coverage 100%, успех на 12 с. Повторы общего final
  в child requests не увеличивают union.

33 новых теста проверяют spatial quality/ACK/lineage, ограничения evidence,
компиляторы, совместимость, usable residual, откат и отклонение подменённого
пригодного покрытия через native replay. Wheel 0.134.0 исполнил полную clear
миссию и экспортировал verified RL/SFT; 414 Python modules и 4 UI assets
совпали с исходниками. Браузер проверил clear/cloud, отдельные метрики,
переключение слоёв, mobile, downloads и независимый replay строк.

При cold bundle readback обнаружен и исправлен порядок выбора полей compact
summary: теперь он не зависит от insertion order словарей. В study каждый
bundle не только записывается, но и заново проверяется после загрузки с диска.
Предварительные bundles в `before-cold-replay-fix` не являются финальными
приёмочными данными. Все семь финальных сценариев пересозданы на исправленном
исходном коде; отдельный transport parity контроль повторён.

На итоговом коде прошёл набор **141 tests**. Пять долгих native integration
сценариев уже прошли в предшествующем полном наборе **112 tests**; после него
менялся только выбор ключей в opt-in compact projection. Хеши остальных
413 Python-модулей совпадают. Финальная выборка повторно включает все compact
и новые quality tests; история проверок отражена в manifest. CI не добавлялся.

Это constructed controls, не сложность всех реальных миссий и не измерение
качества LLM. Сравнение public projection с native quality evaluator —
внутренняя согласованность одной модели, **не независимая физическая валидация**.
Новые сквозные сценарии — optical. Для SAR проверены public predicate/пороги
и прежние native SAR tests; отдельная полная geographic SAR qualification
этим набором не заявляется.

## Область применимости и следующий этап

Качество — существующий spatial sampled surrogate: cloud masks заданы
пользователем; GSD/освещённость/разрешение проверяются в sampled точках.
Это не радиометрия, генерация/обработка изображений, terrain/occlusion,
модель классификатора облаков или подтверждённое качество конкретного прибора.
`source_status` описывает происхождение входа и не заменяет калибровку.

Следующий большой блок: длительные revisit-постановки и ограниченное повторное
использование целей во времени, стоимость/приоритет пересъёмки, явные forecast
uncertainty и независимые проверки областей применимости сенсоров. Нельзя
объявлять текущие sampled результаты доказательством flight readiness.
