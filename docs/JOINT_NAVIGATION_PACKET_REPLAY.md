# Совместная навигация: пакеты, задержки и native-миссия

Блок от 18 ноября 2026 подключает совместное Cartesian-оценивание к исходным
измерениям native-симулятора. Добавлены причинный журнал, пересчёт при поздней
доставке, защита от повторного учёта, checkpoint и отдельная сессия двух
аппаратов в свободном полёте.

Продолжение — [controlled joint navigation](CONTROLLED_JOINT_NAVIGATION.md):
отдельный stream уже учитывает известные импульсы, конечную GCRS/RTN-тягу,
номинальную массу и отмены. Ниже описан исходный coasting-контракт;
автоматическая joint-интеграция управляемых CampaignSession ещё не добавлена.

**Область:** центральная гравитация Земли, два аппарата, синтетические
Cartesian-датчики, совместная Gaussian covariance и локальная EKF-линеаризация.
Нет отправки манёвров или подключения к управляемому CampaignSession.
Его существующие отдельные EKF не заменены. Каталог остаётся 40 рецептов:
этот блок расширяет оценивание, не вводит новую физическую миссию.

## Пакеты и пересчёт

`JointPositionPacket` содержит `actor`, `packet_id`, `epoch_utc`, `frame`,
`acquired_sec`, `received_sec`, `dropped`, `value_si`, `noise_covariance_si`.
Ключ — `(actor, packet_id)`. Идентичная повторная доставка — no-op.
Изменение значения, R, исходного времени доставки или флага пропуска под
прежним ключом — конфликт. Хранится каноническое уведомление о первой
доставке: транспортная повторная попытка не переписывает его метаданные.

Должно выполняться `acquired_sec <= received_sec <= at_sec`. Stream не
принимает ещё не доставленные значения и не хранит их в скрытой очереди.
Кадр — GCRS, строка эпохи буквально совпадает с prior. Уведомление о потере
не содержит значения/R и не корректирует состояние, но сохраняет ID.
Ошибка одного элемента batch отклоняет весь вызов без продвижения времени.

После `receive(at_sec=..., packets=[...])` журнал сортируется по
`(acquired_sec, actor, packet_id)`, оценивание начинается с исходного prior,
а затем прогнозируется до текущего времени. Поздний пакет корректирует
состояние на **времени съёмки**, после чего повторяются все последующие
коррекции. Одновременные независимые измерения имеют фиксированный порядок
для воспроизводимости. ID не доказывает независимость разных продуктов:
шум каждого измерения должен быть независим от prior и других пакетов.

Это ограниченный **полный replay**, не оптимизированный fixed-lag smoother.
По умолчанию максимум 256 пакетов, верхняя граница 2 048, горизонт до 3 600 с.
Переполнение отклоняется; старые измерения не удаляются молча.

## Прогноз состояния и covariance

Средние двух аппаратов интегрируются независимо:

\[
\dot r_i=v_i,\quad \dot v_i=-\mu r_i/\|r_i\|^3,\qquad
A_i=\begin{bmatrix}0&I\\
\mu(3r_ir_i^T/\|r_i\|^5-I/\|r_i\|^3)&0\end{bmatrix}.
\]
\[
A=\operatorname{diag}(A_a,A_b),\qquad
\dot P=AP+PA^T+GQ_aG^T.
\]

`JointStreamSettings.acceleration_psd_si` — постоянная 6×6 continuous white
acceleration PSD, м²/с³, порядок `[a.ax,a.ay,a.az,b.ax,b.ay,b.az]`.
Межаппаратные блоки допускаются. `G` помещает ускорения в производные
скоростей. Это **не** covariance за шаг, которую принимает отдельный API
`JointCartesianEstimate.predict`.

Используется DOP853, `rtol=atol=1e-10`, максимальный шаг 5 с.
Оценки, пересекающие Землю, с радиусом более 10⁹ м или скоростью выше
10⁵ м/с отклоняются. Численные допуски не являются доказанной физической
границей ошибок. Полная P и относительная covariance проверяются до commit.
Коррекции используют Joseph-форму предыдущего
[совместного ядра](JOINT_CARTESIAN_NAVIGATION.md).

Stream принимает абсолютное положение A/B и вектор B−A (`actor="relative"`).
Последний — Cartesian-измерение, не scalar range/range-rate. Native-обёртка
пока генерирует только два абсолютных датчика.

## Native-сессия

`JointCoastNavigation(scenario, sensors, prior, settings=None)` владеет своей
`NavigationSession`. Предоставлены `observe`, `advance`, `checkpoint`,
`from_checkpoint`; внешнее прикрепление управляемого runtime не допускается.

Адаптер `native_position_packets` читает **полную** `measurement_history`,
а не последний пакет из наблюдения. Используются raw value и R. Готовые
estimates/P/NIS отдельных EKF повторно не сливаются. Их NIS-gating также не
переносится: совместный фильтр обрабатывает исходные измерения без отсечения.

Initial means и marginal-блоки prior обязаны совпадать с настройками датчиков.
Cross-covariance объявляет вызывающий код; она не выводится из двух P.
При отсутствии stream settings acceleration PSD составляется из sensor PSD
с нулевым межаппаратным блоком — явная гипотеза независимого process noise.
Можно передать полную допустимую Q отдельно. Калибровка по truth не выполняется.

J2, drag, SRP, third-body, разные эпохи и неподходящие датчики отклоняются
при создании. Публичный view содержит совместную и относительную оценки,
covariance, доставленные innovations/NIS и счётчики. Truth, injected bias
и trainer diagnostics туда не входят. Конфигурация/checkpoint — артефакты
доверенного запуска, их не следует выдавать агенту как наблюдение.

`advance` использует `expected_revision` и `idempotency_key`: повтор запроса
возвращает исходный ответ, конфликт ключа отклоняется. Сначала подготавливаются
оба кандидата — native-session и stream. Сбой бюджета, пересчёта, горизонта
или сериализации оставляет оба исходных состояния без изменений.

Native-кандидат создаётся через публичный cold replay checkpoint. Это дорого:
максимум 128 решений. Это ещё не измеренная масштабируемая архитектура
для тысяч аппаратов. Оптимизация копирования должна сохранить атомарность.

Checkpoint stream сохраняет prior, settings, канонический журнал, время,
hash наблюдения и исходники модели. Восстановление повторяет оценивание,
проверяет конечный hash и каноническую форму. Checkpoint обёртки сохраняет
конфигурацию и журнал advances, восстанавливается повторным исполнением.
Пересчёт внешнего seal не позволяет подменить конечную оценку без проверки
replay. Старые эпизоды и acceptance-записи не перепривязываются.

## Запуск

Пример из репозитория (`examples` не входит в wheel API):

```python
from examples.modeling.joint_stream_study import configuration
from space_env.navigation.joint_coast import JointCoastNavigation

session = JointCoastNavigation(**configuration("latency_inversion"))
first = session.advance(1., expected_revision=0, idempotency_key="first")
assert first["measurement_count"] == 1  # B получен раньше A
restored = JointCoastNavigation.from_checkpoint(session.checkpoint())
second = session.advance(3., expected_revision=1, idempotency_key="second")
assert restored.advance(3., expected_revision=1, idempotency_key="second") == second
```

```bash
python -m pytest -q tests/test_joint_stream.py tests/test_joint_navigation.py \
  tests/test_joint_navigation_study.py tests/test_navigation_measurements.py \
  tests/test_navigation_controls.py tests/test_navigation_finite_forces.py \
  tests/test_relative_envelope.py
python -m examples.modeling.joint_stream_study --output artifacts/my-joint-stream
python -m examples.modeling.joint_stream_study --audit --output artifacts/my-joint-stream
```

**182 теста прошли**, включая 30 новых: запоздание/перестановки, конфликты ID,
дубли без дополнительной коррекции, drops, rollback batch и native-session,
подделки checkpoint с пересчитанным seal, относительное измерение, общий шум
ускорения и сравнение с отдельными прогнозами. Устранены overflow нормировки
PSD и симметризации; экземпляры повторно валидируются после `model_copy`.

## Полученные серии

Три синтетические восьмисекундные серии, по девять public views:

- **nominal**: 10 измерений, без drops; конечная относительная ошибка 0,115 м;
- **latency_inversion**: задержки A 1,5 с / B 0,25 с, 8 измерений;
  относительная ошибка 0,285 м;
- **dropout**: те же задержки, probability 0,4; 5 измерений и 3 уведомления
  о потере, относительная ошибка 0,198 м.

Streaming/batch результаты совпали; checkpoint на четвёртой секунде дал
идентичное продолжение. Пакеты с доставкой после конца горизонта не применены.
Ошибка одного seed — проверка исполнения, не статистическая гарантия.

Аудит повторяет рецепты и сравнивает конфигурацию, public trace, полученную
историю, checkpoint, trainer diagnostics и summary. Подменённые posterior,
raw packet и summary с пересчитанным seal отклонены. Wheel проверен из `/tmp`:
408 `.py/.json` файлов совпали с исходниками, replay/checkpoint прошли.
Ruff и `git diff --check` прошли. CI не добавлен.

Артефакты: `artifacts/joint-stream-20261118/`. Acceptance:
[JOINT_NAVIGATION_PACKET_REPLAY_V1.json](acceptance/JOINT_NAVIGATION_PACKET_REPLAY_V1.json).
Это навигационные трассы: **новый SFT/RL-корпус не выпускался**, LLM не запускались.

## Следующие этапы

1. Управляемые дуги: номинальная масса, импульсы, начало/отмена GCRS/RTN-тяги
   и порядок относительно измерений на той же эпохе.
2. Совместное наблюдение в CampaignSession, политика по joint relative P
   и новый native-оцениваемый SFT/RL-корпус.
3. Коррелированные ошибки датчиков/часов и общие навигационные источники;
   реалистичные относительные сенсоры вместо Cartesian surrogate.
4. Нелинейные Monte Carlo с misspecified prior и held-out геометриями,
   затем оптимизация истории и несколько активных аппаратов.

Physical error bounds, collision probability, контактная динамика и независимая
аппаратная валидация остаются отдельными открытыми задачами.
