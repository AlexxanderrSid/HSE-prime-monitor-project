#!/bin/sh
# Установка от имени пользователя ПРАЙМ. Запускать из каталога проекта.
set -eu
umask 077

fail() { echo "$1" >&2; exit 1; }

[ "$(id -u)" != 0 ] || fail 'Используйте обычного пользователя без sudo.'
[ "$(pwd -P)" = "$HOME/prime-monitor" ] && [ -f uv.lock ] ||
    fail 'Сначала перейдите в $HOME/prime-monitor.'
uv="$HOME/.local/bin/uv"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MPLBACKEND=Agg

# SHA-256 из https://github.com/astral-sh/uv/releases/tag/0.13.15
install_uv() (
    platform="uv-$(uname -m)-unknown-linux-gnu"
    case "$platform" in
        uv-x86_64-*) digest=0bfe1e1319fcf977189b2cae1e39de6525f9412714a580b5c6d209d03e7dceab ;;
        uv-aarch64-*) digest=9c7ffc5ef480251577f6388ef1c09b5d717a61df5b23bdbd03ebf63ee9102767 ;;
        *) fail 'Установите uv для своей архитектуры в ~/.local/bin/uv.' ;;
    esac
    temp=$(mktemp -d)
    trap 'rm -rf "$temp"' EXIT
    cd "$temp"
    curl -fsSL --proto '=https' --proto-redir '=https' --max-time 180 \
        "https://github.com/astral-sh/uv/releases/download/0.13.15/$platform.tar.gz" -o uv.tar.gz
    printf '%s  uv.tar.gz\n' "$digest" | sha256sum --check
    tar -xzf uv.tar.gz "$platform/uv"
    install -Dm700 "$platform/uv" "$uv"
)

case "${1:-}" in
    prepare)
        if [ ! -e "$uv" ] && [ ! -L "$uv" ]; then install_uv; fi
        "$uv" --version
        UV_CONCURRENT_DOWNLOADS=2 UV_CONCURRENT_INSTALLS=1 "$uv" sync --locked --no-dev
        "$uv" run --locked --no-dev prime demo
        ;;
    enable)
        [ -f .env ] && [ ! -L .env ] && [ "$(stat -c %a .env)" = 600 ] ||
            fail 'Настройте .env в корне проекта и задайте chmod 600 .env.'
        .venv/bin/python - <<'PY'
from dotenv import dotenv_values

values = dotenv_values(".env", interpolate=False)
for key in ("PRIME_DSN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
    value = (values.get(key) or "").strip()
    if not value or "ЛОГИН:ПАРОЛЬ" in value:
        raise SystemExit(f"Заполните {key} через scripts/configure.py до включения таймера.")
PY
        [ "$(loginctl show-user "$(id -u)" -p Linger --value)" = yes ] ||
            fail 'Администратору нужно включить linger для пользователя ПРАЙМ.'
        systemd-analyze --user verify deploy/prime-replay.service deploy/prime-replay.timer
        export UV_OFFLINE=1
        "$uv" run --locked --no-dev prime report --date 2026-06-10 --no-telegram
        units="$HOME/.config/systemd/user"
        mkdir -p "$units"
        install -m600 deploy/prime-replay.service deploy/prime-replay.timer "$units/"
        systemctl --user daemon-reload
        systemctl --user enable --now prime-replay.timer
        systemctl --user list-timers prime-replay.timer
        ;;
    *) fail 'Используйте sh deploy/setup-vps.sh prepare или sh deploy/setup-vps.sh enable.' ;;
esac
