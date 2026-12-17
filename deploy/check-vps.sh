#!/bin/sh
# Только чтение системных показателей. Запускать без sudo.
set -eu
export LC_ALL=C

if [ "$(uname -s)" != Linux ]; then
    echo "Запустите проверку на Linux-сервере." >&2
    exit 1
fi

awk -F= '/^(ID|VERSION_ID)=/ {print}' /etc/os-release
printf 'Архитектура: %s, ядер доступно: %s\n' "$(uname -m)" "$(nproc)"
awk '/^MemTotal:|^MemAvailable:|^SwapFree:/ {printf "%s %.0f MiB\n", $1, $2/1024}' /proc/meminfo
df -Pk "$HOME" | awk 'NR==2 {printf "Свободно на разделе домашней папки: %.0f MiB\n", $4/1024}'
printf 'Процесс PID 1: %s\n' "$(cat /proc/1/comm)"

uid=$(id -u)
controllers="/sys/fs/cgroup/user.slice/user-$uid.slice/user@$uid.service/cgroup.controllers"
if [ -r "$controllers" ]; then
    printf 'Контроллеры cgroup v2 для пользовательских служб: %s\n' "$(cat "$controllers")"
else
    echo 'Контроллеры cgroup v2 для пользовательских служб не подтверждены.'
fi
if systemctl --user show --property=Version --value >/dev/null 2>&1; then
    echo 'Сеанс systemd --user доступен.'
    loginctl show-user "$uid" --property=Linger 2>/dev/null || echo 'Статус Linger неизвестен.'
else
    echo 'В этом сеансе systemd --user недоступен.'
fi
