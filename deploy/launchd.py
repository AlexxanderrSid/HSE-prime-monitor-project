"""Подготовить ежедневный запуск replay в macOS. Без --install выводится только XML."""

import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

LABEL = "ru.hse.prime-replay"
ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", help="Установить и включить задание")
    parser.add_argument("--hour", type=int, default=9, choices=range(24), help="Местный час")
    args = parser.parse_args()
    uv = shutil.which("uv")
    if not uv:
        parser.error("Установите uv и добавьте его в PATH")

    job = {
        "Label": LABEL,
        "WorkingDirectory": str(ROOT),
        "ProgramArguments": [os.path.abspath(uv), "run", "--locked", "prime", "replay"],
        "StartCalendarInterval": {"Hour": args.hour, "Minute": 0},
        "EnvironmentVariables": {"MPLBACKEND": "Agg"},
        "Umask": 0o077,
        "StandardOutPath": str(ROOT / "logs/launchd.out.log"),
        "StandardErrorPath": str(ROOT / "logs/launchd.err.log"),
    }
    xml = plistlib.dumps(job)
    if not args.install:
        sys.stdout.buffer.write(xml)
        return

    if sys.platform != "darwin":
        parser.error("Установка доступна только в macOS")
    if not (ROOT / ".env").is_file():
        parser.error("Сначала настройте .env в корне проекта")

    domain = f"gui/{os.getuid()}"
    target = Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    if target.exists():
        parser.error("Задание уже установлено. Для замены см. docs/deployment.md")
    (ROOT / "logs").mkdir(exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("xb") as file:
        file.write(xml)
    subprocess.run(["launchctl", "bootstrap", domain, str(target)], check=True)


if __name__ == "__main__":
    main()
