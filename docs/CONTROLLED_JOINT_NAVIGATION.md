# Совместная навигация при манёврах

Продолжение — [Atomic joint task session](ATOMIC_JOINT_TASK_SESSION.md):
отдельная сессия теперь выполняет native-шаг и совместное оценивание в одном
commit. Ниже описан исходный явный observer bridge; его API сохранён.
CampaignSession с mission goals пока не интегрирован.

Блок от 18 ноября 2026 расширяет
[причинный joint replay](JOINT_NAVIGATION_PACKET_REPLAY.md): теперь оценщик
учитывает известные GCRS-импульсы, конечную GCRS/RTN-тягу обоих аппаратов,
номинальную массу и раннюю отмену двигателя. Добавлены readonly-методы
TaskSession для получения исходных доставленных измерений и известных команд.

Это **центральный двухтельный оценщик** и явный мост к TaskSession,
не автоматическая замена его фильтров. Выбор манёвров в примерах задан
скриптом. Совместная оценка ещё не встроена в наблюдение CampaignSession
или его агентную политику. Новый SFT/RL-корпус в этом блоке не экспортировался.

## Команды и их история

`ControlledJointStream(prior, propulsion, settings=None)` использует прежние
`JointCartesianEstimate`, `JointStreamSettings` и `JointPositionPacket`.
Дополнительно передаются:

- `propulsion`: для обоих акторов `initial_mass_kg`, `dry_mass_kg`, `isp_s`,
  `max_thrust_n`. Это объявленные номинальные значения;
- `JointControl`: `actor`, `command_id`, `kind`, `start_sec` и параметры
  импульса или конечной тяги.

Импульс имеет `frame="GCRS"`, вектор `delta_v_m_s` и необязательную
`velocity_covariance_si` 3×3. Профиль ограничен нормой delta-v до 100 м/с.
Конечная тяга имеет `frame="GCRS"` либо `"RTN"`, единичный `direction`,
`thrust_n` и `end_sec`. Её интервал — `[start_sec,end_sec)`; нулевая длина
допускает немедленную отмену.

Ключ команды — `(actor,command_id)`. Повтор не дублирует delta-v, covariance
или расход. Под прежним ID разрешено только сокращение конца тяги до уже
прошедшего времени: направление, сила и начало не меняются. Возврат к
прежнему длинному интервалу отклоняется. Поздно полученная информация об
отмене вызывает replay, не переписывая уже выданные прошлые наблюдения.

Будущие начала команд, неизвестные акторы, перекрывающиеся двигательные
интервалы одного аппарата, импульс во время его же тяги, превышение тяги
или исчерпание номинального топлива отклоняются. Тяга разных аппаратов
может идти одновременно. Журнал — до 128 команд, горизонт до 3 600 с;
действуют прежние ограничения числа измерений.

## Динамика и масса

Для каждого аппарата интегрируется центральная гравитация с конечной тягой:

\[
\dot r=v,\quad \dot v=-\mu r/\|r\|^3+F\hat d(x)/m(t),
\qquad \dot m=-F/(I_{sp}g_0).
\]

В GCRS направление фиксировано. В RTN базис пересчитывается по текущему
интегрируемому состоянию, а в Jacobian добавляется
`(F/m) rtn_direction_jacobian(x,direction)`. Полная 12×12 covariance
сохраняет межаппаратные блоки и переносится по `Pdot=AP+PAᵀ+GQGᵀ`.
Интеграция не пересекает начало/конец тяги, импульс или эпоху измерения.

Масса между событиями линейно убывает, а импульс использует ракетное
уравнение:

\[
m^+=m^-\exp[-\|\Delta v\|/(I_{sp}g_0)].
\]

Импульс добавляет delta-v и независимую covariance исполнения в блок
скорости соответствующего аппарата. Масса не является состоянием P:
uncertainty массы/Isp/исполнения здесь не оценивается. Два средних движения
динамически независимы; mutual gravity, контакт и ADCS не добавлены.

## Порядок событий

Пересчёт начинается с prior на нуле. Общая временная сетка содержит
измерения, начала/концы тяги, импульсы и конечное время запроса. На эпохе:

1. Завершается интегрирование предыдущего открытого интервала.
2. Обрабатываются измерения по `(actor,packet_id)`.
3. Применяются импульсы по `(actor,command_id)`.
4. Следующий интервал использует актуальную тягу и массу.

Конечный view включает импульсы на своей эпохе. Измерения позиции на
импульсной границе не имеют мгновенного скачка положения. Этот порядок
явный; он не является общим контрактом для будущих датчиков скорости,
камер с экспозицией или относительных измерений с light-time.

Поздний пакет повторяет **и управление, и коррекции**, а не добавляется к
нынешнему состоянию. Ошибка нового command/packet batch не меняет журнал,
время, covariance или номинальную массу stream. Это транзакция самого
оценщика. Внешние `task.step()` и `stream.receive()` — два отдельных вызова:
автоматического атомарного commit между ними пока нет. Интегратору нужно
сохранять native checkpoint перед исполнением либо довести объединённую
обёртку до общего транзакционного контракта.

## Мост к TaskSession

Новые методы:

```python
history = task.navigation_history("a")
controls = task.navigation_controls("a")
```

Оба возвращают независимые копии. История содержит только уже доставленные
raw-пакеты. Команды содержат номинальные значения из известных решений,
без executed thrust, injected error и actual mass. Конец отменённой тяги
берётся из сохранённого журнала NavigationSession: последующий опрос
на восьмой секунде не превращает отмену на второй секунде в восьмисекундную тягу.

Это API доверенного центрального интегратора, не role-filtered actor view.
У него есть доступ к двум датчикам/командам; распределённая видимость
должна задаваться отдельно. Native NIS-gating не переносится на joint stream:
обрабатываются raw-пакеты, без повторного слияния отдельных EKF posteriors.

Stream всегда предполагает central gravity. В примерах setup задаёт именно
такую native-динамику. Произвольный TaskSession с J2/drag/SRP/third-body
не становится согласованным с этим оценщиком от одного вызова bridge.
Согласование профилей — ответственность интегратора до отдельного расширения.

Пример из репозитория:

```python
from examples.modeling.controlled_joint_study import configuration, ingest
from space_env.navigation.joint_controls import ControlledJointStream
from space_env.tasks.session import TaskSession

cfg = configuration("dual_burn")
task = TaskSession(cfg["scenario"], cfg["task"])
joint = ControlledJointStream(cfg["prior"], cfg["propulsion"], cfg["settings"])
task.step({"a": ["burn_a"], "b": ["burn_b"]},
          expected_revision=0, idempotency_key="burns", advance_sec=2.)
view = ingest(task, joint)
assert view["control_count"] == 2
restored = ControlledJointStream.from_checkpoint(joint.checkpoint())
assert restored.observe() == view
```

`examples` не входит в wheel API. Приложение собирает пакеты через
`native_position_packets`, а затем передаёт их и известные команды в
`joint.receive(at_sec=..., packets=..., controls=...)`.

## Проверки и полученные серии

```bash
python -m pytest -q tests/test_joint_controls.py tests/test_joint_stream.py \
  tests/test_joint_navigation.py tests/test_joint_navigation_study.py \
  tests/test_navigation_measurements.py tests/test_navigation_controls.py \
  tests/test_navigation_finite_forces.py tests/test_relative_envelope.py \
  tests/test_rtn_uncertainty.py tests/test_execution_errors.py
python -m examples.modeling.controlled_joint_study --output artifacts/my-controlled-joint
python -m examples.modeling.controlled_joint_study --audit --output artifacts/my-controlled-joint
```

**247 тестов прошли**, включая 27 новых: независимый RK4 RTN, ракетная масса,
impulse covariance, порядок на общей эпохе, оба активных аппарата, отмена,
ошибки batch без commit, checkpoint с пересчитанным seal и native bridge.
Прежний coasting replay также проверен после выделения общего hook.

Пять восьмисекундных серий содержат по пять public joint views:

- **rtn_blackout**: тяга A 4 с, полная потеря измерений; расхождение с native
  положением около 10⁻⁹ м, а у модели без учёта команды — 0,480 м.
  Это согласие общей синтетической модели, не реальная точность навигации;
- **rtn_cancel**: объявленная тяга 6 с отменена на 2 с; номинальная и
  фактическая масса A — 99,998640378 кг;
- **dual_burn**: A использует RTN, B — GCRS; расходы учитываются отдельно;
- **impulse_then_rtn**: импульс A, затем конечная тяга на уменьшенной массе;
- **biased_rtn**: скрытые thrust scale 1,2 и Isp scale 0,9; оценщик остаётся
  номинальным. Масса native 99,996374342 кг против номинальных 99,997280757 кг.

Во всех сериях streaming/batch результаты совпали, а checkpoint на
четвёртой секунде дал идентичное продолжение. Шумные серии имеют конечные
позиционные ошибки A около 0,135–0,137 м, B около 0,162 м для одного seed.
Командная модель не обязана превосходить coast baseline на каждом шумном
коротком эпизоде — все результаты, включая такие сравнения, сохранены.
Статистическое превосходство или калибровка по этим пяти сериям не заявляются.

Ruff и `git diff --check` прошли. Wheel установлен и проверен из `/tmp`
с копиями example helper: все пять профилей и checkpoint прошли; 409
`.py/.json` файлов пакета совпали с исходниками. Отдельный аудит отклоняет
подмены public posterior, эпохи отмены и summary с пересчитанным seal.

Артефакты: `artifacts/controlled-joint-20261118/`. Acceptance:
[CONTROLLED_JOINT_NAVIGATION_V1.json](acceptance/CONTROLLED_JOINT_NAVIGATION_V1.json).
LLM, обучение и новый SFT/RL export не запускались. CI не добавлен.

## Далее

1. Общая атомарная session для native исполнения, joint replay и checkpoint.
2. Joint-наблюдение в CampaignSession, constrained guidance по относительной P,
   терминальные native-цели/keepout и воспроизводимый агентный SFT/RL-корпус.
3. Перенос известных perturbed forces, оценивание mass/engine bias,
   управление ориентацией и ошибки наведения.
4. Нелинейные consistency-исследования, held-out геометрии, длинные миссии
   и оптимизация полного replay. Physical error bounds и collision probability
   остаются отдельными открытыми задачами.
