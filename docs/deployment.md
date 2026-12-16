# Автоматический запуск ПРАЙМ

Выберите одну машину и один планировщик для отправки в Telegram. На каждой машине своя SQLite с историей отправок и последней успешной датой. Два независимых расписания дадут дубли.

- [Системный таймер на небольшом VPS](#small-vps) — вариант команды, лимит 180 МиБ.
- [Mac с launchd](#mac) — ежедневный запуск в сеансе пользователя.
- [Пользовательский таймер на сервере](#user-timer) — отдельная учётная запись с linger, лимит 384 МиБ.

Один запуск `uv run --locked prime replay` обрабатывает один день. Для Mac и пользовательского таймера задайте в `.env` границы `PRIME_REPLAY_START` и `PRIME_REPLAY_END`. Например, диапазона с 2026-08-15 по 2026-08-31 хватит на 17 успешных запусков. После пропуска или сбоя программа продолжит с первого необработанного дня. Часы планировщика влияют на время доставки, дни отчёта всегда считаются по UTC.

<a id="small-vps"></a>

## Системный таймер на небольшом VPS

На сервере команды 16 декабря 2026 года ручной запуск службы завершился с кодом 0. В Telegram пришёл отчёт на 10 апреля по данным 9 апреля. Таймер назначил первый автоматический запуск на 17 декабря в 09:00 МСК.

[Служба](../deploy/system/prime-hse.service) работает от `primehse` без входа пользователя. [Таймер](../deploy/system/prime-hse.timer) запускает её в 06:00 UTC (09:00 МСК), в том числе после перезагрузки. При простое `Persistent=true` позволяет наверстать одно срабатывание. У службы пониженный приоритет, порог памяти 144 МиБ и предел 180 МиБ. Проверьте запас памяти и диска [перед установкой](#server-check). Для этого варианта нужен системный контроллер `memory` в cgroup v2. Настраивать `linger` и запускать `deploy/setup-vps.sh enable` здесь не нужно.

**1. Подготовить сервер.** Пример для чистого поддерживаемого Debian с systemd. Администратор с sudo держит исходники отдельно от рабочей копии. В `branch` укажите ветку, содержащую каталог `deploy/system`. При ошибке любой команды остановитесь.

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates
grep -w memory /sys/fs/cgroup/cgroup.controllers
branch=main
git clone --branch "$branch" https://github.com/AlexxanderrSid/HSE-prime-monitor-project.git "$HOME/prime-src"
sudo mkdir -m 755 /opt/prime-hse
sudo useradd --system --user-group --home-dir /opt/prime-hse/home --no-create-home --shell /usr/sbin/nologin primehse
sudo install -d -m 700 -o primehse -g primehse /opt/prime-hse/home
```

**2. Установить код.** В этом блоке и при обновлении используйте Bash. Функция `prime_job` ограничивает память установки и пробного расчёта. В новом сеансе задайте переменные и функцию заново. Даты в ней совпадают со службой и имеют приоритет над `.env`. В диапазоне 10–30 апреля 2026 года доступен 21 отчёт. На свежей базе первый отчёт относится к данным 9 апреля.

```bash
set -o pipefail
app=/opt/prime-hse/home/prime-monitor
cd "$HOME/prime-src"
prime_job() {
    sudo systemd-run --quiet --wait --collect --pty --pipe \
        -p User=primehse -p Group=primehse -p WorkingDirectory="$app" \
        -p Nice=15 -p MemoryHigh=144M -p MemoryMax=180M -p UMask=0077 \
        --setenv=HOME=/opt/prime-hse/home --setenv=OPENBLAS_NUM_THREADS=1 \
        --setenv=OMP_NUM_THREADS=1 --setenv=MPLBACKEND=Agg \
        --setenv=PRIME_REPLAY_START=2026-04-10 --setenv=PRIME_REPLAY_END=2026-04-30 "$@"
}
```

Проверьте выбранный коммит, затем распакуйте в новый каталог только отслеживаемые файлы. Сценарий `prepare` при первом запуске скачивает uv с проверкой SHA-256, создаёт окружение из `uv.lock` и запускает демо.

```bash
git log -1 --oneline
sudo -Hu primehse mkdir -m 700 "$app" &&
    git archive HEAD | sudo -Hu primehse tar -x -C "$app" &&
    prime_job /bin/sh deploy/setup-vps.sh prepare
```

**3. Проверить подключение.** При первой установке настройте БД и Telegram в интерактивном терминале. Вводите секреты только в скрытые поля мастера. При обновлении с готовым `.env` первую команду пропустите. Убедитесь, что настроены БД и личный чат. Пробный расчёт проверяет БД, оставляет дату на месте и сохраняет локальный отчёт. Доставка в Telegram проверяется отдельно.

```bash
prime_job "$app/.venv/bin/python" scripts/configure.py
sudo stat -c '%U %a' "$app/.env"
prime_job "$app/.venv/bin/python" -c '
from dotenv import dotenv_values
values = dotenv_values(".env", interpolate=False)
if not all(values.get(k) for k in ("PRIME_DSN", "TELEGRAM_CHAT_ID", "TELEGRAM_BOT_TOKEN")):
    raise SystemExit("Проверьте .env")
' &&
    prime_job "$app/.venv/bin/prime" replay --no-telegram
```

**4. Включить расписание.** После успешной проверки и вывода `primehse 600` сверьте файлы службы и таймера с выбранным коммитом. В настройках службы оставьте рабочие каталоги `data/` и `logs/`, созданные при пробном расчёте.

```bash
git diff --exit-code HEAD -- deploy/system &&
    sudo systemd-analyze verify deploy/system/prime-hse.service deploy/system/prime-hse.timer &&
    sudo install -m 644 deploy/system/prime-hse.service deploy/system/prime-hse.timer /etc/systemd/system/ &&
    sudo systemctl daemon-reload &&
    sudo systemctl enable --now prime-hse.timer
```

**5. Проверить работу.** У таймера ожидаются `enabled`, `active` и время ближайшего запуска. По желанию выполните `sudo systemctl start prime-hse.service` один раз. Это реальная отправка, после успеха следующий запуск обработает уже следующую дату. Для завершённого расчёта проверьте `Result=success`, `ExecMainStatus=0` и сводку в Telegram. До первого запуска по расписанию в поле `LAST` таймера может быть `n/a`.

```bash
sudo systemctl is-enabled prime-hse.timer
sudo systemctl is-active prime-hse.timer
sudo systemctl list-timers --all prime-hse.timer --no-pager
sudo systemctl show prime-hse.service -p Result -p ExecMainStatus -p MemoryMax
sudo journalctl -u prime-hse.service --since "8 days ago" --no-pager
sudo tail -n 40 /opt/prime-hse/home/prime-monitor/logs/monitor.log
```

После следующей плановой перезагрузки проверьте время срабатывания ещё раз. Для защиты сохраните журнал минимум за семь дней автоматических запусков. При сбое проверьте оба журнала и [порядок повтора](../README.md#сбои-повторы-и-расписание). Ручная проверка не заменяет историю плановых запусков.

**6. Остановить или обновить.** Для отключения выполните `sudo systemctl disable --now prime-hse.timer`. Проверьте `sudo systemctl show prime-hse.service -p ActiveState` и дождитесь завершения расчёта. Чтобы обновить код, задайте переменные и функцию из шага 2, затем выполните команды ниже. Старая копия остаётся в закрытой домашней папке. Для каждой установки выбирайте свободное имя резервной копии и заранее проверьте место на диске.

```bash
backup="$app.previous-$(date -u +%Y%m%dT%H%M%SZ)"
git pull --ff-only && git log -1 --oneline
```

Если включена командная рассылка, до переноса каталога выполните `sudo systemctl stop prime-team.service`. Это закроет базу подписчиков и завершит процесс, работающий со старой копией проекта. На время обновления команды в Telegram будут недоступны.

После проверки нового коммита перенесите историю и настройки. Полностью завершите этот блок до повторного включения таймера.

```bash
sudo -Hu primehse mv -T "$app" "$backup" &&
    sudo -Hu primehse mkdir -m 700 "$app" &&
    git archive HEAD | sudo -Hu primehse tar -x -C "$app" &&
    sudo -Hu primehse cp -a "$backup/.env" "$backup/data" "$backup/logs" "$app/" &&
    prime_job /bin/sh deploy/setup-vps.sh prepare
```

Для командного режима до включения таймера обновите и каталог `/opt/prime-hse/team`. У модулей в `team/src` приоритет перед кодом из окружения приложения. Переименуйте прежний каталог с помощью `sudo mv -T /opt/prime-hse/team "$backup.team"` и выполните [подготовку командной рассылки](#team) из того же коммита. Сохраните прежние проверенные `sources.json` и `src/prime/cbr-chain.pem`, если они используются. Скопируйте их из резервного каталога на свои места с помощью `sudo install -m 644` до проверки источников. База подписчиков уже перенесена вместе с `data/`. После успешного `prime.bot --check` выполните раздел «Переключение» и проверьте, что `prime-team.service` активна.

Повторите шаги 3–5 без повторной привязки чата. При сбое оставьте таймер отключённым. До первой отправки из новой версии можно вернуть предыдущую копию на исходное место и восстановить соответствующую версию файлов службы. Если подключён командный режим, остановите службу бота, верните также резервную копию каталога `team` и снова запустите бота. Если были отправки, сохраните новые квитанции SQLite, чтобы исключить дубли.

<a id="mac"></a>

## Mac с launchd

После [настройки проекта](../README.md) выполните из его корня в Терминале под обычным пользователем. Первая команда проверяет расчёт без отправки, вторая показывает конфигурацию, третья устанавливает задание на 09:00 по местному времени Mac.

```bash
chmod 600 .env
uv run --locked prime report --date 2026-06-10 --no-telegram
uv run --locked python deploy/launchd.py
uv run --locked python deploy/launchd.py --install
launchctl print "gui/$(id -u)/ru.hse.prime-replay"
```

Другой час можно задать при установке через `--hour 8`. Задание работает в сеансе вошедшего пользователя. При смене часового пояса запуск остаётся привязан к местным часам. Если перенесли проект или `uv`, переустановите задание.

**Проверка с отправкой.** Команда ниже действительно запускает очередной день и при успехе сдвигает дату. Дождитесь завершения, затем проверьте `last exit code = 0` в выводе `launchctl print`, сводку в Telegram и журнал. Ошибки до старта Python ищите в `logs/launchd.err.log`.

```bash
launchctl kickstart "gui/$(id -u)/ru.hse.prime-replay"
tail -n 30 logs/monitor.log
open data/dashboard.html
```

Отключение и удаление задания после завершения текущего запуска

```bash
launchctl bootout "gui/$(id -u)/ru.hse.prime-replay"
rm "$HOME/Library/LaunchAgents/ru.hse.prime-replay.plist"
```

<a id="user-timer"></a>

## Пользовательский таймер на сервере с systemd

<a id="server-check"></a>

### 1. Проверить машину

На Mac из корня проекта замените `my-vps` на привычное имя подключения. Скрипт выполняется на сервере через SSH. Он читает версию ОС, доступную память, место на диске и состояние systemd. Файлы, сетевые настройки и работающие службы остаются без изменений.

```bash
ssh my-vps 'sh -s' < deploy/check-vps.sh
```

Нужен Linux с glibc на x86_64 или aarch64, systemd и доступом к GitHub, PyPI, учебной PostgreSQL, Банку России и Telegram. Подойдёт поддерживаемый Debian, например 13. Для [Debian 11](https://www.debian.org/releases/bullseye/) стандартная LTS завершилась 31 августа 2026 года. На такой машине перед записью секретов проверьте наличие продлённой поддержки или выберите обновлённую ОС. Обновление ОС общего сервера планируйте отдельно.

Для пользовательского таймера на машине с 1 ГБ ОЗУ ориентир перед установкой — около 500 МиБ в `MemAvailable` и 2 ГиБ свободного диска с учётом Python, окружения и кэша. Это запас для первого запуска. Сверьте его с обычной нагрузкой остальных сервисов. Для службы заданы пониженный приоритет, 50% одного ядра, порог памяти 320 МиБ и предел 384 МиБ. Ограничения CPU и памяти зависят от того, какие контроллеры [cgroup v2](https://manpages.debian.org/bullseye/systemd/systemd.resource-control.5.en.html) доступны пользователю. Они действуют только на службу, ручная установка и тесты идут вне неё. Входящие порты не нужны.

### 2. Подготовить пользователя

На чистом Debian администратор устанавливает пакеты и создаёт отдельную учётную запись без пароля. Если подходящая учётная запись уже есть, пропустите создание и укажите её имя во всех командах вместо `prime`. [Linger](https://manpages.debian.org/bullseye/systemd/loginctl.1.en.html) запускает пользовательский systemd при загрузке сервера, даже без сеанса SSH.

```bash
sudo apt-get update
sudo apt-get install -y git curl ca-certificates dbus-user-session libpam-systemd
sudo adduser --disabled-password --gecos "" prime
sudo loginctl enable-linger prime
```

### 2а. Установить код из архива или Git

**Из архива до публикации.** Для первой установки скачайте архив с исходниками. На Mac подставьте своё имя подключения вместо `my-vps` и отправьте на принадлежащий вам сервер только этот архив. Рабочая папка на Mac содержит личные настройки и данные.

```bash
scp "$HOME/Downloads/prime-vps.tar.gz" my-vps:prime-vps.tar.gz
```

На сервере из той же учётной записи администратора проверьте контрольную сумму и сравните с `shasum -a 256 ~/Downloads/prime-vps.tar.gz` на Mac. При несовпадении остановитесь. Для новой учётной записи с домашней папкой `/home/prime` выполните команды ниже. Создание каталога остановит установку, если проект уже есть.

```bash
sha256sum "$HOME/prime-vps.tar.gz"
```

```bash
sudo -u prime mkdir -m 700 /home/prime/prime-monitor &&
    sudo -u prime tar -xzf - --strip-components=1 -C /home/prime/prime-monitor < "$HOME/prime-vps.tar.gz"
```

**Из Git после публикации.** Если выбрали Git, выполните клонирование вместо распаковки архива. До объединения изменений в `main` используйте имя опубликованной ветки проекта.

```bash
branch=main
sudo -u prime git clone --branch "$branch" https://github.com/AlexxanderrSid/HSE-prime-monitor-project.git /home/prime/prime-monitor
```

**После установки любым способом** перейдите в учётную запись проекта через `sudo -iu prime`. При каждом новом входе через sudo снова задайте `XDG_RUNTIME_DIR` перед обращением к systemd.

```bash
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
umask 077
cd "$HOME/prime-monitor"
sh deploy/check-vps.sh
```

### 3. Настроить проект и включить расписание

Проверьте доступность `systemd --user`, `Linger=yes` и контроллеров `memory` и `cpu`. Если нужных контроллеров нет, относитесь к лимитам как к неподтверждённым. Учитывайте это при выборе машины.

```bash
sh deploy/setup-vps.sh prepare
"$HOME/.local/bin/uv" run --locked --no-dev python scripts/configure.py
chmod 600 .env
```

Перед включением выберите диапазон отчётов в `.env`. Если уже отправляли августовские отчёты с Mac и начинаете с чистой SQLite на сервере, можно выбрать `PRIME_REPLAY_START=2026-04-10` и `PRIME_REPLAY_END=2026-04-30`. В этом периоде видны пропуск данных и восстановление. Все 21 отчёт пойдут по одному в день. В расчёте без отправки проверьте дату пробного отчёта, она видна в имени текстового файла.

```bash
"$HOME/.local/bin/uv" run --locked --no-dev prime replay --no-telegram
```

Включите таймер, когда готовы получать отчёты в выбранном чате.

```bash
sh deploy/setup-vps.sh enable
```

- `prepare` использует существующий `~/.local/bin/uv`. Если его нет, скрипт скачивает [uv 0.13.15](https://github.com/astral-sh/uv/releases/tag/0.13.15), сверяет SHA-256 и ставит только бинарный файл `uv`. Затем `uv sync --locked --no-dev` готовит Python 3.12 и окружение без Jupyter. `prime demo` проверяет расчёты на синтетических данных.
- `configure.py` заполняет `.env` на самом сервере. Храните пароль БД и токен только у владельца файла. Не вставляйте секреты в команды, файлы systemd, GitHub Actions или чат.
- `enable` проверяет права файла и конфигурацию systemd, запускает настоящий отчёт за 10.06.2026 с флагом `--no-telegram`. После успешного расчёта копирует два файла из `deploy/` и включает таймер. В службе `UV_OFFLINE=1` запрещает загрузку пакетов самим uv. Приложение обращается к БД и внешним API как обычно.

Задание выполняется раз в день в 06:00 UTC (09:00 МСК). [Persistent=true](https://manpages.debian.org/bullseye/systemd/systemd.timer.5.en.html) инициирует один запуск после простоя, даже если пропущено несколько срабатываний. Это возможно сразу при повторном включении таймера. До подтверждения отправки отчёта и новых алертов дата очередного `replay` остаётся прежней.

### 4. Убедиться, что работает

Для разовой проверки с **реальной отправкой и сдвигом даты** выполните `systemctl --user start prime-replay.service`. После завершения статус `inactive` у одноразовой службы нормален. Ожидаемые значения — `Result=success` и `ExecMainStatus=0`. Убедитесь, что сообщение пришло и у таймера есть следующая дата.

```bash
systemctl --user show prime-replay.service -p Result -p ExecMainStatus
systemctl --user list-timers prime-replay.timer
journalctl --user -u prime-replay.service --since "7 days ago" --no-pager
tail -n 30 "$HOME/prime-monitor/logs/monitor.log"
```

Проверьте расписание после следующей плановой перезагрузки. Сохраните журнал автоматических запусков минимум за семь дней. Ошибки до старта Python и превышение лимита памяти смотрите в журнале systemd. Приложение пытается сообщать о сбоях расчёта в Telegram. При недоступности Telegram проверьте логи и перед повтором разберите неопределённые отправки через `prime resolve` по [README](../README.md).

### 5. Обновить версию

Остановите таймер через `systemctl --user stop prime-replay.timer`. Проверьте `systemctl --user status prime-replay.service` и дождитесь завершения активного расчёта. Сохраните `.env`, `data/` и `logs/`.

**При установке из архива** от имени пользователя `prime` выполните `cd "$HOME" && mv -T -n prime-monitor prime-monitor.previous`. Если каталог `prime-monitor` остался на месте, сначала выберите свободное имя для резервной копии. Установите новую версию в пустую папку по разделу 2а. Вернувшись в учётную запись `prime`, восстановите настройки и историю из резервной копии. При обновлении сохраните диапазон replay и ранее использованный чат.

```bash
cd "$HOME/prime-monitor" &&
    cp -a ../prime-monitor.previous/.env ../prime-monitor.previous/data ../prime-monitor.previous/logs . &&
    sh deploy/setup-vps.sh prepare &&
    sh deploy/setup-vps.sh enable
```

**При установке из Git** перейдите на `main` командой `git switch main`, если проект уже включён в неё. Обновите код и зависимости.

```bash
cd "$HOME/prime-monitor"
git pull --ff-only &&
    sh deploy/setup-vps.sh prepare &&
    sh deploy/setup-vps.sh enable
```

При сбое обновления таймер останется остановленным. Устраните причину и повторите подготовку и включение. Отключить расписание можно командой `systemctl --user disable --now prime-replay.timer`.

<a id="team"></a>

## Командная рассылка и личные команды

Командный режим состоит из двух процессов. В 09:00 МСК таймер вызывает `prime replay` для расчёта и отправки по списку участников. Независимая [служба бота](../deploy/system/prime-team.service) читает готовые сводки и принимает команды. Она не пересчитывает метрики, не открывает сетевых портов и не требует постоянно включённого ноутбука. Ограничение памяти службы составляет 52 МиБ.

### Подготовка

Для [системной установки](#small-vps) с настроенным личным чатом используйте проверенную копию проекта. Здесь и далее предполагается, что команды запускаются администратором с sudo. Положите актуальные модули в отдельный каталог. Пример для первой установки из корня репозитория.

```bash
app=/opt/prime-hse/home/prime-monitor
team=/opt/prime-hse/team
sudo mkdir -m 755 "$team" &&
    git archive HEAD src/prime scripts/check_sources.py scripts/warm_sources.py deploy/system |
    sudo tar --no-same-owner -x -C "$team"
sudo -Hu primehse "$app/.venv/bin/python" -I "$team/scripts/check_sources.py"
```

Проверьте источник русских анекдотов для командного режима. Эта команда не читает настройки Telegram и не меняет расписание.

```bash
sudo -Hu primehse env PYTHONPATH="$team/src" "$app/.venv/bin/python" -B -m prime.joke_api
```

Команда должна подтвердить 64 проверенных текста. Скрипт `check_sources.py` отдельно проверяет ЦБ и прежний сайт анекдотов, которым пользуется только старый обработчик. Если VPS не получает от них ответа, сравните результат с запуском того же скрипта на Mac. Время ожидания на стадии TCP или TLS не устанавливает причину недоступности сайта. Успешный HTTP-ответ с неверным содержимым скрипт выделяет отдельно. Подготовьте запас на машине с доступом к сервисам и скопируйте через SSH только файл открытых данных. Вариант на самом сервере приведён ниже.

```bash
sudo -Hu primehse "$app/.venv/bin/python" -I "$team/scripts/warm_sources.py" "$app/data/sources.json"
sudo install -m 644 "$app/data/sources.json" "$team/sources.json"
```

Если на VPS появляется ошибка TLS 20, Python не может найти издателя при построении цепочки сертификатов. Для ежедневного запроса дополнительно поддерживается файл `src/prime/cbr-chain.pem`. Он нужен только при сбое штатной проверки. Используйте исключительно публичные сертификаты издателей из успешно проверенной цепочки `www.cbr.ru` с доверенным корневым сертификатом. Сертификат сайта и приватные ключи в файл не входят. Для системной установки владельцем файла и каталогов с кодом должен быть root. У службы должен быть доступ только на чтение.

Программа создаёт отдельный TLS-контекст для прямого запроса к `www.cbr.ru/scripts/XML_daily.asp`, проверяет имя и полную цепочку, отклоняет перенаправления. Системное хранилище, соединения с Telegram и PostgreSQL не меняются. Скрипт `check_sources.py` по-прежнему проверяет штатное хранилище. Для проверки именно рабочего модуля без чтения архива, отправки и сдвига даты выполните на сервере

```bash
sudo -Hu primehse "$app/.venv/bin/python" -I -B - "$team/src/prime/external.py" <<'PYTHON'
import runpy, sys
from datetime import date
from decimal import Decimal
day = date(2026, 4, 9)
quote = runpy.run_path(sys.argv[1])["_fetch_usd"](day, attempts=1)
if quote != (day, Decimal("78.3043")):
    raise SystemExit("Контрольный курс не подтверждён")
print("ЦБ OK", *quote)
PYTHON
```

До переключения выполните проверку. Она создаёт отдельную БД подписок в `data/team`, проверяет личный чат и читает последний завершённый отчёт, если он есть. В Telegram ничего не отправляется.

```bash
sudo -Hu primehse env PYTHONPATH="$team/src" PRIME_TEAM_DB=data/team/members.sqlite3 \
    PRIME_SOURCE_CACHE="$team/sources.json" /bin/sh -ec '
        cd "$1"
        .venv/bin/python -B -m prime.bot --check
    ' sh "$app"
```

### Переключение

Убедитесь, что расчёт завершён. Если ранее запускали службу только для анекдотов, отключите её через `sudo systemctl disable --now prime-joke.service`. Остановите другие процессы приёма команд с тем же токеном. Список подписчиков и файл открытых данных задаёт [дополнение к настройкам ежедневной службы](../deploy/system/80-team.conf). Расписание сохраняется.

```bash
sudo systemd-analyze verify "$team/deploy/system/prime-team.service" &&
    sudo install -m 644 "$team/deploy/system/prime-team.service" /etc/systemd/system/ &&
    sudo install -d -m 755 /etc/systemd/system/prime-hse.service.d &&
    sudo install -m 644 "$team/deploy/system/80-team.conf" /etc/systemd/system/prime-hse.service.d/ &&
    sudo systemctl daemon-reload &&
    sudo systemctl enable --now prime-team.service
systemctl list-timers --all prime-hse.timer --no-pager
sudo journalctl -u prime-team.service -n 15 --no-pager
```

Проверьте `/help`, `/report` и `/alerts` в чате владельца. После `/invite` сообщите код только участникам. С нового аккаунта до ввода кода сводка недоступна. После ввода кода проверьте `/report`, отключите рассылку через `/unsubscribe` и верните её через `/subscribe`. При первой автоматической доставке сравните количество подписчиков с журналом. Не запускайте для проверки новый `replay`.

Для возврата к рассылке владельцу выключите `prime-team.service`, удалите только установленный вами файл `/etc/systemd/system/prime-hse.service.d/80-team.conf` и выполните `sudo systemctl daemon-reload`. При наличии предыдущей службы для анекдотов можно снова включить её. База подписчиков сохраняется. При обновлении проекта учитывайте, что командный код загружается из `/opt/prime-hse/team/src` с приоритетом перед установленным пакетом.
