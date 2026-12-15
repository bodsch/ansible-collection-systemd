# -*- coding: utf-8 -*-
# Every module's DOCUMENTATION / EXAMPLES / RETURN must be valid YAML;
# otherwise ansible-doc and ansible-test sanity fail for that module.
#
# The blocks are read via ast, so the modules are not imported (no dbus etc.).

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import ast
import pathlib

import pytest
import yaml

MODULE_DIR = pathlib.Path(__file__).resolve().parents[4] / "plugins" / "modules"
MODULES = sorted(p for p in MODULE_DIR.glob("*.py") if p.name != "__init__.py")


def _doc_blocks(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    blocks = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id in ("DOCUMENTATION", "EXAMPLES", "RETURN")
            and isinstance(node.value, ast.Constant)
        ):
            blocks[node.targets[0].id] = node.value.value
    return blocks


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.stem)
def test_doc_blocks_are_valid_yaml(path):
    blocks = _doc_blocks(path)

    assert "DOCUMENTATION" in blocks

    for name, text in blocks.items():
        try:
            yaml.safe_load(text)
        except yaml.YAMLError as exc:
            pytest.fail(f"{path.name}: {name} is not valid YAML: {exc}")


@pytest.mark.parametrize("path", MODULES, ids=lambda p: p.stem)
def test_return_is_a_mapping_of_documented_values(path):
    text = _doc_blocks(path).get("RETURN")
    if not text or not text.strip():
        pytest.skip("no RETURN block")

    data = yaml.safe_load(text)

    assert isinstance(data, dict)
    for key, value in data.items():
        assert isinstance(value, dict) and "description" in value, (
            f"{path.name}: RETURN entry '{key}' has no description"
        )
