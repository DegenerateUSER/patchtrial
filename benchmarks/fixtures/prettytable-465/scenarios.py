import json
from pathlib import Path
import sys

from prettytable import PrettyTable

HORIZONTAL = ["l", "r", "c"]
VERTICAL = ["t", "b", "m"]
ROWS = [["first", "second", "third"]]


def snapshot(table):
    return {
        "fields": table.field_names,
        "align": {key: value for key, value in table.align.items() if key != "base_align_value"},
        "valign": dict(table.valign),
        "rows": table.rows,
    }


def field_setup(fields, constructor=False):
    align = dict(zip(fields, HORIZONTAL))
    valign = dict(zip(fields, VERTICAL))
    if constructor:
        table = PrettyTable(fields, align=align, valign=valign)
    else:
        table = PrettyTable(fields)
        table.align = align
        table.valign = valign
    table.add_rows(ROWS)
    return table


def rename(old, stages, constructor=False):
    table = field_setup(old, constructor)
    for fields in stages:
        table.field_names = fields
    return snapshot(table)


def apply_recipe(recipe):
    table = PrettyTable(recipe["before"])
    table.align = dict(zip(recipe["before"], recipe["horizontal"]))
    table.valign = dict(zip(recipe["before"], recipe["vertical"]))
    table.add_rows(recipe["rows"])
    for fields in recipe["stages"]:
        table.field_names = fields
    return snapshot(table)


match sys.argv[1]:
    case "reported":
        cases = {
            "full-rename": rename(["A", "B", "C"], [["X", "Y", "Z"]]),
            "partial-rename": rename(["A", "B", "C"], [["A", "Y", "Z"]], constructor=True),
        }
    case "collisions":
        cases = {
            "swap": rename(["A", "B", "C"], [["B", "A", "C"]], constructor=True),
            "forward-overlap": rename(["A", "B", "C"], [["B", "C", "D"]], constructor=True),
            "backward-overlap": rename(["A", "B", "C"], [["D", "A", "B"]], constructor=True),
        }
    case "lifecycle":
        cases = {
            "repeated-unicode-rename": rename(["A", "B", "C"], [["名称", "Méthode", "状態"], ["名前", "Résumé", "状態"]]),
            "styles-assigned-after-construction": rename(["A", "B", "C"], [["A", "B", "Z"]]),
        }
    case "controls":
        invalid = field_setup(["A", "B", "C"])
        try:
            invalid.field_names = ["Only one field"]
        except ValueError:
            validation = "ValueError"
        else:
            validation = "accepted"
        empty = PrettyTable()
        empty.field_names = ["Name", "Count", "Status"]
        identity = PrettyTable(["A", "B", "C"])
        identity.add_rows(ROWS)
        identity.field_names = ["A", "B", "C"]
        cases = {
            "reject-invalid-rename": snapshot(invalid) | {"validation": validation},
            "first-fields": snapshot(empty),
            "identity-with-defaults": snapshot(identity),
        }
    case "additional":
        recipes = json.loads(Path("reviewed-reproduction.json").read_text())
        cases = {name: apply_recipe(recipe) for name, recipe in recipes.items()}
    case _:
        raise ValueError("Unknown replay case")
print(json.dumps(cases, sort_keys=True))
