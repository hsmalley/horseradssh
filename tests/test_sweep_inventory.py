"""Sweep coverage of the star command registries.

Every registered *command must reach benchmarks/star_sweep.py as a check
(or a deliberate skip/warn), so a command cannot ship real-SSH-untested: the
registries are enumerated from the plugin tree the shell loads, the sweep's
check labels are read from its source, and both directions are asserted. A
new command with no sweep check fails; a sweep check naming a command that
was renamed or removed fails too. No fleet needed - this is the static half
of the release gate (make sweep is the dynamic half).
"""

import ast
import importlib
import pkgutil
from pathlib import Path

import radssh.extra_plugins
import radssh.plugins
from radssh.star_commands import commands as builtin_commands

SWEEP = Path(__file__).resolve().parents[1] / "benchmarks" / "star_sweep.py"

# One sweep label that covers more than one registered command
LABEL_ALIASES = {"*?/*help": ("*?", "*help")}

# Sweep checks that are suite-level health checks, not command names
NON_COMMAND_LABELS = {"*star dispatch"}


def registered_commands() -> set[str]:
    """Every name in every star_commands registry, built-ins included."""
    names = set(builtin_commands)
    for package in (radssh.plugins, radssh.extra_plugins):
        for module_info in pkgutil.iter_modules(package.__path__):
            module = importlib.import_module(f"{package.__name__}.{module_info.name}")
            registry = getattr(module, "star_commands", None)
            if isinstance(registry, dict):
                names |= set(registry)
    return names


def sweep_labels() -> set[str]:
    """First-argument labels of every check/skip/warn in the sweep source."""
    tree = ast.parse(SWEEP.read_text())
    labels: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"check", "skip", "warn"}
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            label = node.args[0].value
            labels.update(LABEL_ALIASES.get(label, (label,)))
    return labels


EXPECTED_COMMANDS = frozenset(
    {
        "*?",
        "*add",
        "*alias",
        "*auth",
        "*banner",
        "*cd",
        "*chef",
        "*chunk",
        "*drop",
        "*enable",
        "*err",
        "*exit",
        "*fwd",
        "*genders",
        "*get",
        "*grep",
        "*help",
        "*history",
        "*info",
        "*jump",
        "*lines",
        "*match",
        "*noerr",
        "*nomatch",
        "*output",
        "*pause",
        "*playback",
        "*propagate",
        "*push",
        "*pushkey",
        "*quota",
        "*record",
        "*result",
        "*retry",
        "*run",
        "*sftp",
        "*sh",
        "*status",
        "*tar",
        "*tbz",
        "*tgz",
        "*tty",
        "*vars",
        "*words",
    }
)


def test_registry_matches_the_pinned_manifest():
    """The registries contain exactly the pinned command set.

    The directional tests above compare registries against sweep labels,
    but deleting a whole plugin file removes its registry entry and its
    sweep check together: nothing goes missing, nothing goes stale. The
    pin makes any add or removal from any star_commands registry a
    conscious edit to this one list.
    """
    assert registered_commands() == EXPECTED_COMMANDS


def test_every_registered_command_reaches_the_sweep():
    missing = registered_commands() - sweep_labels()
    assert missing == set(), (
        f"registered commands with no sweep check in {SWEEP.name}: {sorted(missing)}"
    )


def test_every_sweep_label_names_a_real_command():
    stale = sweep_labels() - registered_commands() - NON_COMMAND_LABELS
    assert stale == set(), f"sweep labels naming no registered command: {sorted(stale)}"
