"""Автономная витрина уже рассчитанных отчётов для просмотра без сети."""

import json
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

from prime.telegram import format_report


def render_dashboard(reports: list[dict], output: Path, *, selected: str = "") -> None:
    """Встроить историю в HTML и заменить предыдущую версию одним переименованием."""
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    if selected and selected not in {r["report_date"] for r in reports}:
        raise ValueError("Для выбранной даты отчёта нет")
    template = template.replace("__SELECTED__", date.fromisoformat(selected).isoformat() if selected else "")
    # Даже строка с </script> в названии канала должна остаться частью JSON.
    rows = [dict(report, summary=format_report(report)) for report in reports]
    data = json.dumps(rows, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    html = template.replace("__REPORTS__", data.replace("<", r"\u003c"))
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as folder:
        temporary = Path(folder) / output.name
        temporary.write_text(html, encoding="utf-8")
        temporary.replace(output)
