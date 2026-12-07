"""Per-function histogram of mutmut survivors for pre-release triage.

`mutmut results` prints every mutant the suite failed to kill as one flat
list; past a few thousand mutants that list is unreadable and hides where
the risk actually sits. This report joins the survivor statuses against the
per-file totals in mutants/**/*.meta and prints:

  - status totals and kill rate: repo-wide, the security-critical modules
    as one rollup (ssh, known_hosts, authmgr, pkcs), and every module
  - the functions carrying the most survivors, with each function's kill rate
  - one module's functions only, with --module <name>

It runs automatically at the end of `make mutmut`; run it alone with:

    python scripts/mutant_histogram.py [--top N] [--module NAME]

A completed `mutmut run` is required (this shells out to `mutmut results`).
The output is a report, not a gate: AGENTS.md gives the survivor read to a
human before a release, and the per-function view is how that read stays
short - security modules first, cosmetic tails last.
"""

import argparse
import json
import re
import subprocess  # nosec B404 - runs `mutmut results` only, fixed argv
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
# Modules where a silent behavior change is a security change, not cosmetics
SECURITY_MODULES = ("ssh", "known_hosts", "authmgr", "pkcs")
# radssh[.pkg].mod.x[ǁClassǁ]function__mutmut_N for methods and
# radssh[.pkg].mod.x_function__mutmut_N for module functions: the module
# form carries an 'x_' separator the report must strip or every name
# gains a leading underscore (caught by test_func_key_splits_a_module_...)
MUTANT_ID_RE = re.compile(r"(radssh(?:\.\w+)*?)\.x(.+)__mutmut_\d+$")


def func_key(mutant_id: str) -> tuple[str, str]:
    """Map a mutant id to (module, [Class.]function); unparseable ids keep themselves."""
    match = MUTANT_ID_RE.match(mutant_id)
    if not match:
        return (mutant_id, "?")
    module = match.group(1).removeprefix("radssh.")
    rest = match.group(2)
    if rest.startswith("\u01c1"):  # ǁClassǁfunction
        parts = rest.split("\u01c1")
        if len(parts) != 3:
            return (mutant_id, "?")
        return (module, f"{parts[1]}.{parts[2]}")
    return (module, rest[1:] if rest.startswith("_") else rest)


def parse_results(text: str) -> dict[str, str]:
    """Parse `mutmut results` lines: '    <id>: <status>' -> {id: status}."""
    statuses: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or ": " not in line:
            continue
        mutant_id, status = line.rsplit(": ", 1)
        statuses[mutant_id] = status
    return statuses


def load_statuses() -> dict[str, str]:
    """Run `mutmut results` and parse it; fail with a pointer when no audit exists."""
    proc = subprocess.run(  # nosec B603: fixed argv list, shell=False
        [sys.executable, "-m", "mutmut", "results"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    if proc.returncode != 0:
        sys.exit(
            f"mutmut results failed ({proc.returncode}): {proc.stderr.strip()}\n"
            "Run `make mutmut` first - the histogram needs a completed audit."
        )
    return parse_results(proc.stdout)


def load_totals() -> Counter:
    """Total mutant count per (module, function) from the per-file .meta records."""
    totals: Counter = Counter()
    for meta_path in sorted((REPO_ROOT / "mutants").rglob("*.meta")):
        for mutant_id in json.loads(meta_path.read_text())["exit_code_by_key"]:
            totals[func_key(mutant_id)] += 1
    if not totals:
        sys.exit("no mutants/**/*.meta found - run `make mutmut` first.")
    return totals


def aggregate(statuses: dict[str, str], totals: Counter) -> dict:
    """Per-function and per-module counts; killed is total minus every non-killed status."""
    per_function: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for mutant_id, status in statuses.items():
        if status == "killed":
            continue  # results may list killed mutants someday; totals already count them
        per_function[func_key(mutant_id)][status] += 1

    def roll(key_items) -> dict[str, int]:
        row: dict[str, int] = defaultdict(int)
        for key in key_items:
            row["total"] += totals[key]
            for status, count in per_function.get(key, {}).items():
                if status != "killed":
                    row[status] += count
        row["killed"] = row["total"] - row["survived"] - row["no tests"] - row["timeout"]
        return dict(row)

    functions = sorted(totals, key=lambda key: (-roll_status(per_function, key, "survived"), key))
    return {
        "totals": roll(totals),
        "modules": {
            mod: roll([k for k in totals if k[0] == mod]) for mod in sorted({k[0] for k in totals})
        },
        "functions": {key: roll([key]) for key in functions},
        "per_function_status": per_function,
    }


def roll_status(per_function: dict, key: tuple[str, str], status: str) -> int:
    return per_function.get(key, Counter()).get(status, 0)


def kill_rate(row: dict) -> int:
    return round(100 * row.get("killed", 0) / row["total"]) if row.get("total") else 0


def print_row(label: str, row: dict, width: int) -> None:
    print(
        f"  {label:<{width}} total={row['total']:<6} killed={row.get('killed', 0):<6}"
        f" survived={row.get('survived', 0):<5} no-tests={row.get('no tests', 0):<4}"
        f" timeout={row.get('timeout', 0):<4} kill%={kill_rate(row):>3}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--top", type=int, default=25, help="functions to show (default 25)")
    parser.add_argument("--module", help="show only this module's functions")
    opts = parser.parse_args()

    statuses = load_statuses()
    report = aggregate(statuses, load_totals())
    totals = report["totals"]
    covered = totals["total"] - totals.get("no tests", 0)

    print()
    print(
        f"mutant histogram: {totals['total']} mutants - {totals.get('killed', 0)} killed,"
        f" {totals.get('survived', 0)} survived, {totals.get('no tests', 0)} no tests,"
        f" {totals.get('timeout', 0)} timeout"
        f" (kill rate {kill_rate(totals)}% of all, {round(100 * totals.get('killed', 0) / covered)}% of covered)"
    )

    print("\nsecurity-critical rollup:")
    for module in SECURITY_MODULES:
        if module in report["modules"]:
            print_row(module, report["modules"][module], 13)

    print("\nall modules (by survivors):")
    ordered = sorted(report["modules"], key=lambda m: (-report["modules"][m].get("survived", 0), m))
    for module in ordered:
        print_row(module, report["modules"][module], 13)

    print(f"\ntop {opts.top} functions by survivors:")
    shown = 0
    for (module, function), row in report["functions"].items():
        if opts.module and module != opts.module:
            continue
        if (
            row.get("survived", 0) == 0
            and row.get("no tests", 0) == 0
            and row.get("timeout", 0) == 0
        ):
            continue
        print_row(f"{module}.{function}", row, 48)
        shown += 1
        if shown >= opts.top:
            break
    if opts.module and shown == 0:
        sys.exit(f"module {opts.module!r} has no mutants - pick from: {', '.join(ordered)}")


if __name__ == "__main__":
    main()
