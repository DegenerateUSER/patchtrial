from pathlib import Path
from string import Template
import sys

from money import dollars


def render(kind, currency, cents):
    path = Path(__file__).parent / "templates" / f"{kind}.txt"
    template = Template(path.read_text(encoding="ascii"))
    return template.substitute(currency=currency, amount=f"{dollars(cents):.2f}").strip()


if __name__ == "__main__":
    print(render(sys.argv[1], sys.argv[2], int(sys.argv[3])))
