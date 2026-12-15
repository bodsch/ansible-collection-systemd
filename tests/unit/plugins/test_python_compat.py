# -*- coding: utf-8 -*-
# Modules and module_utils run on the managed node. Supported targets are
# Debian 12+ (Python 3.11) and Ubuntu 22.04+ (Python 3.10), so the plugins
# must not use syntax or APIs that need Python 3.11 or newer.
#
# Checked statically via ast (the test itself may run on a newer Python).

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import ast
import pathlib
import sys

import pytest

MINIMUM = "3.10"

PLUGINS = pathlib.Path(__file__).resolve().parents[3] / "plugins"
FILES = sorted(
    p for sub in ("modules", "module_utils") for p in (PLUGINS / sub).rglob("*.py")
)

# modules that do not exist on the minimum version: name -> version
NEW_MODULES = {"tomllib": "3.11"}

# names imported from a module that are newer: (module, name) -> version
NEW_NAMES = {
    ("typing", "Self"): "3.11",
    ("typing", "LiteralString"): "3.11",
    ("typing", "Never"): "3.11",
    ("typing", "assert_never"): "3.11",
    ("typing", "reveal_type"): "3.11",
    ("typing", "Required"): "3.11",
    ("typing", "NotRequired"): "3.11",
    ("typing", "override"): "3.12",
    ("enum", "StrEnum"): "3.11",
    ("datetime", "UTC"): "3.11",
    ("itertools", "batched"): "3.12",
}


def _findings(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []

    for node in ast.walk(tree):
        line = getattr(node, "lineno", "?")
        kind = type(node).__name__

        if kind == "TryStar":
            found.append(f"{line}: 'except*' needs 3.11")
        elif kind == "TypeAlias":
            found.append(f"{line}: 'type X = ...' needs 3.12")
        elif getattr(node, "type_params", None):
            found.append(f"{line}: generic parameter syntax '[T]' needs 3.12")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in NEW_MODULES:
                    found.append(f"{line}: module '{root}' needs {NEW_MODULES[root]}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split(".")[0]
            if root in NEW_MODULES:
                found.append(f"{line}: module '{root}' needs {NEW_MODULES[root]}")
            for alias in node.names:
                version = NEW_NAMES.get((node.module, alias.name))
                if version:
                    found.append(f"{line}: {node.module}.{alias.name} needs {version}")
        elif (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and (node.value.id, node.attr) in NEW_NAMES
        ):
            version = NEW_NAMES[(node.value.id, node.attr)]
            found.append(f"{line}: {node.value.id}.{node.attr} needs {version}")

    return found


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(PLUGINS)))
def test_plugin_runs_on_minimum_python(path):
    assert _findings(path) == [], f"plugins must run on Python {MINIMUM}"


def _needs(version, *args):
    """Probe source that only parses on ``version`` or newer."""
    return pytest.param(
        *args,
        marks=pytest.mark.skipif(
            sys.version_info < version,
            reason=f"syntax needs Python {'.'.join(map(str, version))} to parse",
        ),
    )


@pytest.mark.parametrize(
    "source,expected",
    [
        _needs((3, 11), "try:\n    pass\nexcept* ValueError:\n    pass\n", "except*"),
        ("import tomllib\n", "tomllib"),
        ("from typing import Self\n", "typing.Self"),
        ("import datetime\nx = datetime.UTC\n", "datetime.UTC"),
        _needs((3, 12), "type Alias = int\n", "type X"),
        _needs((3, 12), "def f[T](x: T) -> T:\n    return x\n", "generic"),
    ],
)
def test_checker_detects_newer_constructs(tmp_path, source, expected):
    path = tmp_path / "probe.py"
    path.write_text(source)

    assert any(expected in finding for finding in _findings(path))


@pytest.mark.parametrize(
    "source",
    [
        "x: str | None = None\n",
        "s = 'a'.removeprefix('a')\n",
        "match 1:\n    case 1:\n        pass\n",
        "def f(a, /, b):\n    return (y := a)\n",
    ],
)
def test_checker_allows_python_3_10_constructs(tmp_path, source):
    path = tmp_path / "probe.py"
    path.write_text(source)

    assert _findings(path) == []
