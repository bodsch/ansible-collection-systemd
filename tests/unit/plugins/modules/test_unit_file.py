# Unit tests for the unit_file module.

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import hashlib
import copy
import os
import stat
import tempfile

import pytest

import ansible_collections.bodsch.systemd.plugins.modules.unit_file as uf
from ansible_collections.bodsch.systemd.plugins.modules.unit_file import (
    SystemdUnitFile,
)


class FakeModule:
    def __init__(self, params=None):
        self.params = params or {}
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


def make_unit_file(params=None):
    unit_file = SystemdUnitFile.__new__(SystemdUnitFile)
    unit_file.module = FakeModule(params)
    return unit_file


def test_resolve_scope_system_defaults():
    unit_file = make_unit_file()
    base, owner, group = unit_file._resolve_scope("system", None, None, None, None)

    assert base == "/lib/systemd/system"
    assert owner == "root"
    assert group == "root"


def test_resolve_scope_user_defaults(monkeypatch):
    class _PW:
        pw_dir = "/home/alice"
        pw_gid = 1001

    class _GR:
        gr_name = "alice"

    monkeypatch.setattr(uf.pwd, "getpwnam", lambda name: _PW())
    monkeypatch.setattr(uf.grp, "getgrgid", lambda gid: _GR())

    unit_file = make_unit_file()
    base, owner, group = unit_file._resolve_scope(
        "user", "alice", None, None, None
    )

    assert base == "/home/alice/.config/systemd/user"
    assert owner == "alice"
    assert group == "alice"


def test_resolve_scope_user_explicit_values_win(monkeypatch):
    class _PW:
        pw_dir = "/home/alice"
        pw_gid = 1001

    class _GR:
        gr_name = "alice"

    monkeypatch.setattr(uf.pwd, "getpwnam", lambda name: _PW())
    monkeypatch.setattr(uf.grp, "getgrgid", lambda gid: _GR())

    unit_file = make_unit_file()
    result = unit_file._resolve_scope(
        "user", "alice", "/custom/units", "service-owner", "service-group"
    )

    assert result == ("/custom/units", "service-owner", "service-group")


def test_resolve_scope_unknown_user_fails(monkeypatch):
    def _raise(name):
        raise KeyError(name)

    monkeypatch.setattr(uf.pwd, "getpwnam", _raise)
    unit_file = make_unit_file()

    with pytest.raises(SystemExit):
        unit_file._resolve_scope("user", "ghost", None, None, None)

    assert "ghost" in unit_file.module.fail_args["msg"]


def test_user_scope_uses_home_for_units_and_drop_ins(monkeypatch):
    class _PW:
        pw_dir = "/home/alice"
        pw_gid = 1001

    class _GR:
        gr_name = "alice"

    monkeypatch.setattr(uf.pwd, "getpwnam", lambda name: _PW())
    monkeypatch.setattr(uf.grp, "getgrgid", lambda gid: _GR())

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


def test_ensure_directory_assigns_owner_group_and_mode(tmp_path):
    unit_file = make_unit_file()
    unit_file.owner = "alice"
    unit_file.group = "users"
    directory = tmp_path / "config" / "systemd" / "user"

    unit_file._ensure_directory(str(directory))

    assert directory.is_dir()
    assert [call[1] for call in unit_file.module.owner_calls] == ["alice"] * 3
    assert [call[1] for call in unit_file.module.group_calls] == ["users"] * 3
    assert [call[1] for call in unit_file.module.mode_calls] == ["0755"] * 3


def test_install_reconciles_ownership_when_content_is_unchanged(monkeypatch, tmp_path):
    class _Checksum:
        def checksum(self, plaintext):
            return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()

        def checksum_from_file(self, path):
            with open(path, "rb") as unit_file:
                return hashlib.sha256(unit_file.read()).hexdigest()

    module = FakeModule()

    def set_owner(*args):
        module.owner_calls.append(args)
        return True

    def set_group(*args):
        module.group_calls.append(args)
        return True

    monkeypatch.setattr(module, "set_owner_if_different", set_owner)
    monkeypatch.setattr(module, "set_group_if_different", set_group)

    destination = tmp_path / "backup.service"
    content = "[Unit]\nDescription=Backup\n"
    destination.write_text(content)

    unit_file = make_unit_file()
    unit_file.module = module
    unit_file.owner = "alice"
    unit_file.group = "users"
    unit_file.checksum = _Checksum()

    result = unit_file._SystemdUnitFile__install(content, str(destination))

    assert result["changed"]
    assert module.owner_calls == [(str(destination), "alice", False)]
    assert module.group_calls == [(str(destination), "users", False)]
    assert destination.read_text() == content


def test_run_writes_user_unit_and_drop_in_with_target_ownership(monkeypatch, tmp_path):
    class _PW:
        pw_dir = str(tmp_path / "home")
        pw_gid = 1001

    class _GR:
        gr_name = "users"

    class _Checksum:
        def __init__(self, module):
            pass

        def checksum(self, plaintext):
            return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()

        def checksum_from_file(self, path):
            if not os.path.exists(path):
                return None
            with open(path, "rb") as unit_file:
                return hashlib.sha256(unit_file.read()).hexdigest()

    monkeypatch.setattr(uf.pwd, "getpwnam", lambda name: _PW())
    monkeypatch.setattr(uf.grp, "getgrgid", lambda gid: _GR())
    monkeypatch.setattr(uf, "Checksum", _Checksum)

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
    drop_in_path = os.path.join(
        base_path, "backup.service.d", "environment.conf"
    )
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


class _HashChecksum:
    def __init__(self, module=None):
        pass

    def checksum(self, plaintext):
        return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()

    def checksum_from_file(self, path):
        if not os.path.exists(path):
            return None
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()


@pytest.fixture
def user_env(monkeypatch, tmp_path):
    """Hermetic user scope below tmp_path; returns (base_path, params factory)."""

    class _PW:
        pw_dir = str(tmp_path / "home")
        pw_gid = 1001

    class _GR:
        gr_name = "users"

    monkeypatch.setattr(uf.pwd, "getpwnam", lambda name: _PW())
    monkeypatch.setattr(uf.grp, "getgrgid", lambda gid: _GR())
    monkeypatch.setattr(uf, "Checksum", _HashChecksum)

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


def _drop_in(name, value):
    return {"name": name, "state": "present", "Service": {"Environment": [value]}}


_UNIT = {"Unit": {"Description": "Per-user backup"}}


def _run(params):
    return SystemdUnitFile(FakeModule(copy.deepcopy(params))).run()


def test_run_is_idempotent(user_env):
    _, params = user_env
    p = params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT)

    assert _run(p)["changed"]
    assert not _run(p)["changed"]


def test_run_reports_change_when_only_drop_in_changes(user_env):
    _, params = user_env
    _run(params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT))

    result = _run(params(drop_ins=[_drop_in("env", "A=2")], unit_file=_UNIT))

    assert result["changed"]


def test_run_reports_change_when_earlier_drop_in_changes(user_env):
    _, params = user_env
    _run(params(drop_ins=[_drop_in("first", "A=1"), _drop_in("second", "B=1")]))

    result = _run(
        params(drop_ins=[_drop_in("first", "A=2"), _drop_in("second", "B=1")])
    )

    assert result["changed"]


def test_run_does_not_mutate_module_params(user_env):
    _, params = user_env
    p = params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT)
    module = FakeModule(copy.deepcopy(p))

    SystemdUnitFile(module).run()

    assert module.params == p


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
    with open(unit_path) as fh:
        assert "Per-user backup" in fh.read()


def test_overwrite_defaults_to_true():
    captured = {}

    class _StopModule(Exception):
        pass

    def fake_module(argument_spec, **kwargs):
        captured.update(argument_spec)
        raise _StopModule

    import unittest.mock as mock

    with mock.patch.object(uf, "AnsibleModule", fake_module):
        with pytest.raises(_StopModule):
            uf.main()

    assert captured["overwrite"]["default"] is True


# ---------------------------------------------------------------------------
# atomic write path
# ---------------------------------------------------------------------------


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_run_does_not_use_a_temporary_directory(user_env, monkeypatch):
    _, params = user_env

    def _no_mkdtemp(*args, **kwargs):
        raise AssertionError("tempfile.mkdtemp() must not be used")

    monkeypatch.setattr(tempfile, "mkdtemp", _no_mkdtemp)

    assert _run(params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT))["changed"]


def test_new_files_get_mode_0644(user_env):
    base_path, params = user_env

    _run(params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT))

    assert _mode(os.path.join(base_path, "backup.service")) == 0o644
    assert _mode(os.path.join(base_path, "backup.service.d", "env.conf")) == 0o644


def test_overwrite_keeps_mode_of_existing_file(user_env):
    base_path, params = user_env
    unit_path = os.path.join(base_path, "backup.service")
    os.makedirs(base_path)
    with open(unit_path, "w") as fh:
        fh.write("# hand-made\n")
    os.chmod(unit_path, 0o640)

    assert _run(params(unit_file=_UNIT))["changed"]

    assert _mode(unit_path) == 0o640


def test_run_leaves_no_staging_files_behind(user_env):
    base_path, params = user_env

    _run(params(drop_ins=[_drop_in("env", "A=1")], unit_file=_UNIT))

    assert sorted(os.listdir(base_path)) == ["backup.service", "backup.service.d"]
    assert os.listdir(os.path.join(base_path, "backup.service.d")) == ["env.conf"]


def test_failed_write_keeps_existing_file_intact(user_env, monkeypatch):
    base_path, params = user_env
    unit_path = os.path.join(base_path, "backup.service")
    os.makedirs(base_path)
    with open(unit_path, "w") as fh:
        fh.write("# hand-made\n")

    # a non-str payload makes fh.write() raise inside the AtomicFileWriter context
    monkeypatch.setattr(
        SystemdUnitFile, "_SystemdUnitFile__template", lambda self, data: 42
    )
    monkeypatch.setattr(_HashChecksum, "checksum", lambda self, plaintext: "x")

    with pytest.raises(TypeError):
        _run(params(unit_file=_UNIT))

    with open(unit_path) as fh:
        assert fh.read() == "# hand-made\n"
    assert os.listdir(base_path) == ["backup.service"]
