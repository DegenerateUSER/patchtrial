import io
import json
from pathlib import Path
import sys

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

plan = json.loads(Path("fixture_plan.json").read_text())
outputs = {}
for key, case in plan[sys.argv[1]].items():
    stream = io.StringIO()
    console = Console(file=stream, width=case["width"], color_system=None)
    table = Table(
        *case["headers"],
        min_width=case.get("minimum"),
        expand=case.get("expand", False),
        show_header=case.get("show_header", True),
        show_edge=case.get("show_edge", True),
    )
    if case.get("row"):
        table.add_row(*case["row"])
    target = Panel(table, width=case["panel"]) if "panel" in case else table
    try:
        console.print(target)
    except Exception as error:
        outputs[key] = {
            "error": type(error).__name__,
            "message": str(error),
            "text": stream.getvalue(),
        }
    else:
        outputs[key] = {"error": None, "text": stream.getvalue()}
print(json.dumps(outputs, ensure_ascii=True))
