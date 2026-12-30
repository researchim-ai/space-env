# Ограничения чтения mission bundles

2 декабря 2026. `verify_mission` ограничивает объём входных файлов и вложенность
JSON до native replay. Это следующий этап после [проверки целостности](BUNDLE_PREFLIGHT.md):
полный replay остаётся обязательным для принятого bundle.

## Контракт

По умолчанию разрешены до 256 MiB на файл, 1 GiB суммарно, 1 MiB на manifest
и 128 уровней вложенности объектов/массивов. Сумма включает manifest и все
объявленные файлы. Границы включительные; меньший из применимых лимитов имеет
приоритет. Эти значения — политика допуска, а не квалифицированный предел
размера миссии или обещание потребления памяти.

```python
from space_env.industrial.workbench import BundleReadLimits, verify_mission

verified = verify_mission(
    "/path/to/bundle",
    limits=BundleReadLimits(
        max_file_bytes=64 * 1024**2,
        max_total_bytes=256 * 1024**2,
        max_manifest_bytes=1024**2,
        max_json_depth=96,
    ),
)
```

Поля требуют положительных целых чисел: bool, дроби и строки не приводятся
к числам. Максимальная разрешённая настройка вложенности — 256.
Объект настроек неизменяемый; словарь вместо `BundleReadLimits` отклоняется.

```bash
python -m space_env.industrial.workbench verify /path/to/bundle \
  --max-file-bytes 67108864 \
  --max-total-bytes 268435456 \
  --max-manifest-bytes 1048576 \
  --max-json-depth 96
```

До разбора больших документов проверяется размер всего объявленного набора.
Размер manifest ограничен уже при первом чтении. При каждом чтении запрашивается
не более остаточного бюджета плюс один байт для обнаружения превышения;
накопленный расход считается по фактически прочитанным байтам. Рост файла после
проверки метаданных не снимает ограничение чтения. Обход каталога останавливается
после восьмого элемента: bundle v1 допускает максимум семь, включая manifest.

До `json.loads` выполняется проверка вложенности с учётом кавычек и escape-последовательностей.
Скобки внутри строк не расходуют бюджет. Это не отдельный JSON parser:
синтаксис, UTF-8, повторяющиеся ключи, finite values и seals проверяются как раньше.

Повторная проверка после replay использует те же лимиты и полностью проверяет
digests/seals. Её разобранные документы освобождаются по одному. В первом проходе
RL/SFT documents также не сохраняются после проверки digest: последующее сравнение
канонических training bytes использует их SHA-256. Episode, report, timeline
и уведомления об источниках сохраняются для сопоставления с native результатом.

## Совместимость и воспроизведение

Writer `save_mission`, manifest v1 и формат RL/SFT не меняются. Корректные данные
в пределах лимитов проходят тот же полный `prepare_training` и native replay.
Прежний вызов `verify_mission(directory)` работает с новой политикой по умолчанию.
Для больших доверенных bundles лимиты можно явно увеличить; это не отключает replay.
Исторические source-bound эпизоды по-прежнему требуют своих исходников и окружения.

```bash
python -m pytest -q tests/test_bundle_limits.py tests/test_bundle_preflight.py \
  tests/test_mission_workbench.py tests/test_training_preparation.py
python -m examples.modeling.bundle_limits_study --output /tmp/space-bundle-limits
```

Study заново исполняет короткую синтетическую оптическую миссию, сохраняет
RL/SFT и проверяет bundle с точными фактическими байтовыми границами.
Корректный bundle проходит один replay; превышение размера отклоняется без replay.
Отдельно измеряются три прохода preflight с сохранением документов и три
без сохранения. Это наблюдения Python `tracemalloc`, а не peak RSS всего worker.
На локальном bundle 666 258 байт после прохода оставалось около 1,42 MB
Python allocations с документами и 53 kB без них; peak обоих проходов оставался
около 2,20 MB. Эти числа не доказывают уменьшение пиковых затрат native replay.

Артефакты: `artifacts/bundle-limits-20261202/`.
Итоговые прогоны — `final-study`, `final-tests.xml`, `final-dist`,
`final-installed-bundle` и `final-installed-smoke.json`; остальные прогоны
относятся к промежуточным версиям. Receipt:
[`BUNDLE_RESOURCE_LIMITS_V1.json`](acceptance/BUNDLE_RESOURCE_LIMITS_V1.json).

## Что остаётся

Байтовые лимиты не задают жёсткий предел RSS: JSON-объекты, canonical serialization,
owned snapshots и native replay требуют дополнительной памяти. JSON по-прежнему
разбирается целиком на один файл; это не streaming dataset reader.
Ограничение числа операций/CPU и wall time worker, отмена процесса,
распаковка недоверенных архивов и защита от конкурентной подмены файлов на уровне
ОС относятся к следующим отдельным этапам. Эта функция читает локальный каталог,
не принимает архивы и не является sandbox для недоверенного процесса.
