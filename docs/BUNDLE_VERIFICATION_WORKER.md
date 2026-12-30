# Отдельный процесс для проверки mission bundles

4 декабря 2026. `verify_mission_isolated` запускает обычный `verify_mission`
в новом Python interpreter. Доступны wall-time deadline и отмена из другого
потока. Результат возвращается только после завершения worker с кодом 0,
проверки привязанного к запуску ответа и последней проверки deadline/cancellation.
Физика, replay, требования source/environment и RL/SFT eligibility не меняются.

```python
from threading import Event
from space_env.industrial.bundle_worker import verify_mission_isolated
from space_env.industrial.workbench import BundleReadLimits

cancel = Event()  # другой поток может вызвать cancel.set()
verified = verify_mission_isolated(
    "/path/to/bundle",
    timeout_sec=120,
    cancel_event=cancel,
    limits=BundleReadLimits(max_total_bytes=256 * 1024**2),
)
```

Функция блокирует вызывающий поток. Для UI/server её нужно запускать через
собственный executor, не блокируя event loop. Веб-очередь заданий здесь не добавлена.
Установленный до вызова Event предотвращает запуск процесса. Во время работы
родитель проверяет Event и монотонный deadline с интервалом до 50 ms; это
период polling, а не гарантия времени реакции ОС. Deadline включает startup
дочернего interpreter, чтение, replay и получение ответа. Завершение процесса
и его reap могут добавить время после deadline.

```bash
python -m space_env.industrial.workbench verify /path/to/bundle \
  --timeout-sec 120 --max-total-bytes 268435456
```

Без `--timeout-sec` CLI сохраняет синхронное поведение. Значение по умолчанию
Python-функции — 300 секунд. Timeout должен быть конечным положительным числом;
bool/строки не принимаются. [Байтовые лимиты](BUNDLE_RESOURCE_LIMITS.md)
передаются в worker без изменения.

## Завершение и ошибки

- `TimeoutError`: истёк deadline; положительный результат не принимается.
- `VerificationCancelled`: установлен Event; положительный результат не принимается.
- `BundleVerificationError` (`ValueError`): native validator отклонил bundle.
- `VerificationWorkerError`: crash, ненулевой exit code, отсутствие, превышение
  размера или неправильная структура ответа worker.

`valid=True, success=False` остаётся корректным результатом проверки эпизода
неуспешной миссии. Опциональный `task_accepted` сохраняется, если его возвращает
native verifier. Проверка не превращает такие записи в успешные SFT-примеры.

Worker читает исходный bundle, не записывая в него. Служебные request/result
живут в отдельном временном каталоге и удаляются при выходе, включая исключения.
Ответ создаётся атомарно после полного `verify_mission`, содержит случайный
nonce запуска и ограничен 16 KiB при чтении родителем. stdout/stderr направлены
в DEVNULL: неограниченный лог не накапливается в памяти родителя. Ожидаемые
ошибки передаются в ответе ограниченным сообщением; traceback не возвращается.

На POSIX создаётся новая сессия; при любом выходе из управляющего блока
останавливается принадлежащая worker группа процессов, прямой ребёнок reap-ится.
На Windows завершается и reap-ится прямой ребёнок: Job Object и гарантия
завершения дерева процессов не реализованы. Отмена намеренно жёсткая:
промежуточный replay не считается проверенным и не используется как checkpoint.

## Локальные свидетельства

```bash
python -m pytest -q tests/test_bundle_worker.py tests/test_bundle_limits.py \
  tests/test_bundle_preflight.py tests/test_mission_workbench.py
python -m examples.modeling.bundle_worker_study --output /tmp/space-bundle-worker
```

Study заново создаёт короткую синтетическую оптическую миссию, сохраняет RL/SFT
и сравнивает полные результаты synchronous/worker replay. Negative controls:
байтовый бюджет, очень короткий deadline, заранее установленная отмена.
Хеши всех входных файлов должны остаться неизменными. Тесты дополнительно
проверяют отмену работающего subprocess, cleanup/reap, отказ при некорректном
протоколе и завершение Linux-descendant в группе процессов.

Артефакты: `artifacts/bundle-worker-20261204/`. Измерения относятся к короткой
синтетической миссии и включают startup overhead; это не throughput SLA.
Итоговые прогоны — `final-study`, `final-tests.xml`, `final-dist`,
`final-installed-bundle` и `final-installed-smoke.json`. Другие прогоны —
промежуточные. Receipt:
[`BUNDLE_VERIFICATION_WORKER_V1.json`](acceptance/BUNDLE_VERIFICATION_WORKER_V1.json).

## Область применения

Это управление доверенным локальным кодом проверки, не security sandbox.
Ограничения RSS/CPU, сетевой/файловой изоляции и контейнерный supervisor
не добавлены. Nonce связывает ответ с запуском, но не является подписью
доверенного автора. Независимые процессы используют установленную библиотеку
и окружение текущего interpreter; исходники во время проверки должны быть
неизменяемыми. Исторические source-bound bundles требуют своей версии кода.

Долгоживущая очередь, concurrency/admission control, progress API и resume после
отмены остаются следующими отдельными этапами. Масштабирование длительных миссий
и достоверность физических моделей требуют самостоятельной квалификации.
