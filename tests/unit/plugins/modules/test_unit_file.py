# Unit tests for the unit_file module.
#
# Path/ownership resolution and the actual file handling live in
# module_utils/unit_files.py and are tested in
# tests/unit/plugins/module_utils/test_unit_files.py. These tests cover the
# module wiring: which files are written where, result aggregation,
# `overwrite` and that module.params stay untouched.

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import copy
import os
import stat
from unittest import mock

import pytest

from ansible_collections.bodsch.systemd.plugins.module_utils import unit_files
import ansible_collections.bodsch.systemd.plugins.modules.unit_file as uf
from ansible_collections.bodsch.systemd.plugins.modules.unit_file import (
    SystemdUnitFile,
)


class FakeModule:
    def __init__(self, params=None):
        self.params = params or {}
        self.check_mode = False
        self.fail_args = None
        self.owner_calls = []
        self.group_calls = []
        self.mode_calls = []

    def log(self, *args, **kwargs):
        pass

    def set_owner_if_different(self, *args):
        self.owner_calls.append(args)

    def set_group_if_different(self, *args):
        self.group_calls.append(args)

    def set_mode_if_different(self, *args):
        self.mode_calls.append(args)

    def fail_json(self, **kwargs):
        self.fail_args = kwargs
        raise SystemExit(kwargs.get("msg", "fail_json"))


def _patch_user(monkeypatch, home, group="users"):
    class _PW:
        pw_dir = home
        pw_gid = 1001

    class _GR:
        gr_name = group

    monkeypatch.setattr(unit_files.pwd, "getpwnam", lambda name: _PW())
    monkeypatch.setattr(unit_files.grp, "getgrgid", lambda gid: _GR())


def test_user_scope_uses_home_for_units_and_drop_ins(monkeypatch):
    _patch_user(monkeypatch, "/home/alice", group="alice")

    unit_file = SystemdUnitFile(
        FakeModule(
            {
                "unit_type": "service",
                "name": "backup",
                "scope": "user",
                "user": "alice",
            }
        )
    )

    expected_path = "/home/alice/.config/systemd/user"
    assert unit_file.base_path == expected_path
    assert unit_file.drop_in_base_path == expected_path


def test_system_scope_puts_drop_ins_below_etc():
    unit_file = SystemdUnitFile(
        FakeModule({"unit_type": "service", "name": "backup", "scope": "system"})
    )

    assert unit_file.unit_file_path == "/lib/systemd/system/backup.service"
    assert unit_file.drop_in_directory == "/etc/systemd/system/backup.service.d"


def test_run_writes_user_unit_and_drop_in_with_target_ownership(monkeypatch, tmp_path):
    _patch_user(monkeypatch, str(tmp_path / "home"))

    base_path = str(tmp_path / "home" / ".config" / "systemd" / "user")
    module = FakeModule(
        {
            "unit_type": "service",
            "name": "backup",
            "state": "present",
            "scope": "user",
            "user": "alice",
            "path": base_path,
            "owner": None,
            "group": None,
            "drop_ins": [
                {
                    "name": "environment",
                    "state": "present",
                    "Service": {"Environment": ["BACKUP=1"]},
                }
            ],
            "unit_file": {"Unit": {"Description": "Per-user backup"}},
        }
    )

    result = SystemdUnitFile(module).run()

    unit_path = os.path.join(base_path, "backup.service")
    drop_in_path = os.path.join(base_path, "backup.service.d", "environment.conf")
    assert result["changed"]
    assert os.path.exists(unit_path)
    assert os.path.exists(drop_in_path)
    assert any(call[:2] == (unit_path, "alice") for call in module.owner_calls)
    assert any(call[:2] == (unit_path, "users") for call in module.group_calls)
    assert any(call[:2] == (drop_in_path, "alice") for call in module.owner_calls)
    assert any(call[:2] == (drop_in_path, "users") for call in module.group_calls)


# ---------------------------------------------------------------------------
# run(): change aggregation, input immutability and `overwrite`
# ---------------------------------------------------------------------------


@pytest.fixture
def user_env(monkeypatch, tmp_path):
    """Hermetic user scope below tmp_path; returns (base_path, params factory)."""
    _patch_user(monkeypatch, str(tmp_path / "home"))

    base_path = str(tmp_path / "units")

    def params(drop_ins=None, unit_file=None, overwrite=True, state="present"):
        return {
            "unit_type": "service",
            "name": "backup",
            "state": state,
            "overwrite": overwrite,
            "scope": "user",
            "user": "alice",
            "path": base_path,
            "owner": None,
            "group": None,
            "drop_ins": drop_ins if drop_ins is not None else [],
            "unit_file": unit_file if unit_file is not None else {},
        }

    return base_path, params


def _drop_in(name, value, state="present"):
    return {"name": name, "state": state, "Service": {"Environment": [value]}}


_UNIT = {"Unit": {"Description": "Per-user backup"}}


def _run(params):
    return SystemdUnitFile(FakeModule(copy.deepcopy(params))).run()


def test_run_is_idempotent(user_env):
    _unused, params = user_env
    p = params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT)

    assert _run(p)["changed"]
    assert not _run(p)["changed"]


def test_run_reports_change_when_only_drop_in_changes(user_env):
    _unused, params = user_env
    _run(params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT))

    result = _run(params(drop_ins=[_drop_in("env", "A=2")], unit_file=_UNIT))

    assert result["changed"]


def test_run_reports_change_when_earlier_drop_in_changes(user_env):
    _unused, params = user_env
    _run(params(drop_ins=[_drop_in("first", "A=1"), _drop_in("second", "B=1")]))

    result = _run(
        params(drop_ins=[_drop_in("first", "A=2"), _drop_in("second", "B=1")])
    )

    assert result["changed"]


def test_run_does_not_mutate_module_params(user_env):
    _unused, params = user_env
    p = params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT)
    module = FakeModule(copy.deepcopy(p))

    SystemdUnitFile(module).run()

    assert module.params == p


def test_new_files_get_mode_0644(user_env):
    base_path, params = user_env

    _run(params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT))

    for path in (
        os.path.join(base_path, "backup.service"),
        os.path.join(base_path, "backup.service.d", "env.conf"),
    ):
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o644


def test_absent_only_drop_ins_do_not_create_drop_in_directory(user_env):
    base_path, params = user_env

    result = _run(params(drop_ins=[_drop_in("env", "A=1", state="absent")]))

    assert not result["changed"]
    assert not os.path.exists(os.path.join(base_path, "backup.service.d"))


def test_state_absent_removes_unit_and_marked_drop_ins(user_env):
    base_path, params = user_env
    _run(params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT))

    result = _run(
        params(
            drop_ins=[_drop_in("env", "A=1", state="absent")],
            unit_file=_UNIT,
            state="absent",
        )
    )

    assert result["changed"]
    assert not os.path.exists(os.path.join(base_path, "backup.service"))
    assert not os.path.exists(os.path.join(base_path, "backup.service.d", "env.conf"))


def test_overwrite_false_keeps_existing_files(user_env):
    base_path, params = user_env
    unit_path = os.path.join(base_path, "backup.service")
    drop_in_path = os.path.join(base_path, "backup.service.d", "env.conf")
    os.makedirs(os.path.dirname(drop_in_path))
    for path in (unit_path, drop_in_path):
        with open(path, "w") as fh:
            fh.write("# hand-made\n")

    result = _run(
        params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT, overwrite=False)
    )

    assert not result["changed"]
    assert "overwrite" in result["msg"]
    for path in (unit_path, drop_in_path):
        with open(path) as fh:
            assert fh.read() == "# hand-made\n"


def test_overwrite_false_still_creates_missing_files(user_env):
    base_path, params = user_env

    result = _run(params(unit_file=_UNIT, overwrite=False))

    assert result["changed"]
    assert os.path.exists(os.path.join(base_path, "backup.service"))


def test_overwrite_true_replaces_existing_file(user_env):
    base_path, params = user_env
    unit_path = os.path.join(base_path, "backup.service")
    os.makedirs(base_path)
    with open(unit_path, "w") as fh:
        fh.write("# hand-made\n")

    result = _run(params(unit_file=_UNIT, overwrite=True))

    assert result["changed"]
    assert result["msg"] == "The unit-file was successfully changed"
    with open(unit_path) as fh:
        assert "Per-user backup" in fh.read()


def test_overwrite_defaults_to_true():
    captured = {}

    class _StopModule(Exception):
        pass

    def fake_module(argument_spec, **kwargs):
        captured.update(argument_spec)
        raise _StopModule

    with mock.patch.object(uf, "AnsibleModule", fake_module):
        with pytest.raises(_StopModule):
            uf.main()

    assert captured["overwrite"]["default"] is True


def test_state_absent_keeps_drop_ins_that_are_not_marked_absent(user_env):
    # "With C(absent), only drop-ins marked with C(state=absent) are removed" -
    # removing an unmarked drop-in would silently drop configuration
    base_path, params = user_env
    _run(params(drop_ins=[_drop_in("keep", "A=1"), _drop_in("gone", "B=1")], unit_file=_UNIT))

    result = _run(
        params(
            drop_ins=[_drop_in("keep", "A=1"), _drop_in("gone", "B=1", state="absent")],
            unit_file=_UNIT,
            state="absent",
        )
    )

    drop_in_dir = os.path.join(base_path, "backup.service.d")
    assert result["changed"]
    assert os.listdir(drop_in_dir) == ["keep.conf"]
    assert not os.path.exists(os.path.join(base_path, "backup.service"))
