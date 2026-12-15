# -*- coding: utf-8 -*-
# Unit tests for plugins/module_utils/unit_files.py (shared by unit_file and
# systemd_timer). Everything runs below tmp_path; no root, no systemd.

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import os
import stat

import pytest

import ansible_collections.bodsch.systemd.plugins.module_utils.unit_files as uf
from ansible_collections.bodsch.systemd.plugins.module_utils.unit_files import (
    ensure_directory,
    install_file,
    remove_file,
    resolve_scope,
)


class FakeModule:
    """
    AnsibleModule stand-in.

    Owner/group changes are only recorded (changing them needs root); their
    return value is configurable. Mode changes are applied for real so the
    resulting file mode can be asserted.
    """

    def __init__(self, check_mode=False, owner_differs=False, group_differs=False):
        self.check_mode = check_mode
        self.owner_differs = owner_differs
        self.group_differs = group_differs
        self.fail_args = None
        self.owner_calls = []
        self.group_calls = []
        self.mode_calls = []

    def set_owner_if_different(self, path, owner, changed):
        self.owner_calls.append((path, owner))
        return self.owner_differs or changed

    def set_group_if_different(self, path, group, changed):
        self.group_calls.append((path, group))
        return self.group_differs or changed

    def set_mode_if_different(self, path, mode, changed):
        self.mode_calls.append((path, mode))
        wanted = int(mode, 8)
        if stat.S_IMODE(os.stat(path).st_mode) == wanted:
            return changed
        if not self.check_mode:
            os.chmod(path, wanted)
        return True

    def fail_json(self, **kwargs):
        self.fail_args = kwargs
        raise SystemExit(kwargs.get("msg", "fail_json"))


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


@pytest.fixture
def alice(monkeypatch):
    class _PW:
        pw_dir = "/home/alice"
        pw_gid = 1001

    class _GR:
        gr_name = "alice"

    monkeypatch.setattr(uf.pwd, "getpwnam", lambda name: _PW())
    monkeypatch.setattr(uf.grp, "getgrgid", lambda gid: _GR())


# ---------------------------------------------------------------------------
# resolve_scope
# ---------------------------------------------------------------------------


def test_resolve_scope_system_defaults():
    assert resolve_scope(FakeModule(), "system", None, None, None, None) == (
        "/lib/systemd/system",
        "root",
        "root",
    )


def test_resolve_scope_system_explicit_values_win():
    assert resolve_scope(
        FakeModule(), "system", None, "/etc/systemd/system", "www-data", "www-data"
    ) == ("/etc/systemd/system", "www-data", "www-data")


def test_resolve_scope_user_defaults(alice):
    assert resolve_scope(FakeModule(), "user", "alice", None, None, None) == (
        "/home/alice/.config/systemd/user",
        "alice",
        "alice",
    )


def test_resolve_scope_user_explicit_path_keeps_derived_owner(alice):
    assert resolve_scope(FakeModule(), "user", "alice", "/custom/dir", None, None) == (
        "/custom/dir",
        "alice",
        "alice",
    )


def test_resolve_scope_user_explicit_values_win(alice):
    assert resolve_scope(
        FakeModule(), "user", "alice", "/custom/units", "service-owner", "service-group"
    ) == ("/custom/units", "service-owner", "service-group")


def test_resolve_scope_user_without_named_group_uses_gid(monkeypatch):
    class _PW:
        pw_dir = "/home/alice"
        pw_gid = 4711

    def _no_group(gid):
        raise KeyError(gid)

    monkeypatch.setattr(uf.pwd, "getpwnam", lambda name: _PW())
    monkeypatch.setattr(uf.grp, "getgrgid", _no_group)

    assert resolve_scope(FakeModule(), "user", "alice", None, None, None)[2] == "4711"


def test_resolve_scope_unknown_user_fails(monkeypatch):
    def _raise(name):
        raise KeyError(name)

    monkeypatch.setattr(uf.pwd, "getpwnam", _raise)
    module = FakeModule()

    with pytest.raises(SystemExit):
        resolve_scope(module, "user", "ghost", None, None, None)

    assert "ghost" in module.fail_args["msg"]


# ---------------------------------------------------------------------------
# ensure_directory
# ---------------------------------------------------------------------------


def test_ensure_directory_assigns_owner_group_and_mode_to_new_dirs(tmp_path):
    module = FakeModule()
    directory = tmp_path / "config" / "systemd" / "user"

    ensure_directory(module, str(directory), "alice", "users")

    assert directory.is_dir()
    assert [c[1] for c in module.owner_calls] == ["alice"] * 3
    assert [c[1] for c in module.group_calls] == ["users"] * 3
    assert [c[1] for c in module.mode_calls] == ["0755"] * 3


def test_ensure_directory_leaves_existing_dirs_alone(tmp_path):
    module = FakeModule()

    ensure_directory(module, str(tmp_path), "alice", "users")

    assert module.owner_calls == module.group_calls == module.mode_calls == []


# ---------------------------------------------------------------------------
# install_file
# ---------------------------------------------------------------------------


def test_install_creates_file_and_parents_with_mode_0644(tmp_path):
    module = FakeModule()
    path = tmp_path / "units" / "backup.service"

    res = install_file(module, str(path), "A\n", "alice", "users")

    assert res["changed"] and res["created"] and res["content_changed"]
    assert path.read_text() == "A\n"
    assert _mode(path) == 0o644
    # missing parent created with target ownership
    assert (str(tmp_path / "units"), "alice") in module.owner_calls


def test_install_is_idempotent(tmp_path):
    module = FakeModule()
    path = str(tmp_path / "backup.service")

    install_file(module, path, "A\n", "alice", "users")
    res = install_file(module, path, "A\n", "alice", "users")

    assert not res["changed"]
    assert not res["content_changed"]
    assert res["before"] == "A\n"


def test_install_keeps_mode_of_existing_file(tmp_path):
    path = tmp_path / "backup.service"
    path.write_text("old\n")
    path.chmod(0o640)

    res = install_file(FakeModule(), str(path), "new\n", "alice", "users")

    assert res["changed"] and not res["created"]
    assert res["before"] == "old\n"
    assert _mode(path) == 0o640


def test_install_applies_explicit_mode_without_content_change(tmp_path):
    path = tmp_path / "backup.timer"
    path.write_text("A\n")
    path.chmod(0o644)

    res = install_file(FakeModule(), str(path), "A\n", "root", "root", mode="0600")

    assert res["changed"] and not res["content_changed"]
    assert _mode(path) == 0o600


def test_install_reconciles_ownership_without_content_change(tmp_path):
    path = tmp_path / "backup.service"
    path.write_text("A\n")
    module = FakeModule(owner_differs=True)

    res = install_file(module, str(path), "A\n", "alice", "users")

    assert res["changed"] and not res["content_changed"]
    assert module.owner_calls == [(str(path), "alice")]
    assert module.group_calls == [(str(path), "users")]


def test_install_without_overwrite_leaves_existing_file_untouched(tmp_path):
    path = tmp_path / "backup.service"
    path.write_text("hand-made\n")
    module = FakeModule(owner_differs=True)

    res = install_file(module, str(path), "new\n", "alice", "users", overwrite=False)

    assert res["skipped"] and not res["changed"]
    assert path.read_text() == "hand-made\n"
    assert module.owner_calls == []


def test_install_without_overwrite_still_creates_missing_file(tmp_path):
    path = tmp_path / "backup.service"

    res = install_file(FakeModule(), str(path), "A\n", "alice", "users", overwrite=False)

    assert res["changed"] and res["created"]
    assert path.read_text() == "A\n"


def test_install_check_mode_writes_nothing(tmp_path):
    module = FakeModule(check_mode=True)
    path = tmp_path / "units" / "backup.service"

    res = install_file(module, str(path), "A\n", "alice", "users")

    assert res["changed"] and res["created"]
    assert not (tmp_path / "units").exists()
    assert module.owner_calls == []


def test_install_check_mode_keeps_existing_content(tmp_path):
    path = tmp_path / "backup.service"
    path.write_text("old\n")

    res = install_file(FakeModule(check_mode=True), str(path), "new\n", "a", "b")

    assert res["changed"] and res["before"] == "old\n"
    assert path.read_text() == "old\n"


def test_install_rewrites_unreadable_file(tmp_path):
    path = tmp_path / "backup.service"
    path.write_bytes(b"\xff\xfe broken")

    res = install_file(FakeModule(), str(path), "A\n", "alice", "users")

    assert res["content_changed"]
    assert path.read_text() == "A\n"


def test_install_leaves_no_staging_files_behind(tmp_path):
    install_file(FakeModule(), str(tmp_path / "a.service"), "A\n", "x", "y")
    install_file(FakeModule(), str(tmp_path / "a.service"), "B\n", "x", "y")

    assert os.listdir(tmp_path) == ["a.service"]


def test_install_failed_write_keeps_existing_file_intact(tmp_path):
    path = tmp_path / "backup.service"
    path.write_text("hand-made\n")

    # a non-str payload makes fh.write() raise inside the AtomicFileWriter context
    with pytest.raises(TypeError):
        install_file(FakeModule(), str(path), 42, "alice", "users")

    assert path.read_text() == "hand-made\n"
    assert os.listdir(tmp_path) == ["backup.service"]


# ---------------------------------------------------------------------------
# remove_file
# ---------------------------------------------------------------------------


def test_remove_existing_file(tmp_path):
    path = tmp_path / "backup.service"
    path.write_text("A\n")

    assert remove_file(FakeModule(), str(path))
    assert not path.exists()


def test_remove_missing_file_is_no_change(tmp_path):
    assert not remove_file(FakeModule(), str(tmp_path / "missing.service"))


def test_remove_in_check_mode_keeps_file(tmp_path):
    path = tmp_path / "backup.service"
    path.write_text("A\n")

    assert remove_file(FakeModule(check_mode=True), str(path))
    assert path.exists()


def test_remove_failure_fails_module(tmp_path, monkeypatch):
    path = tmp_path / "backup.service"
    path.write_text("A\n")

    def _deny(p):
        raise PermissionError("denied")

    monkeypatch.setattr(uf.os, "remove", _deny)
    module = FakeModule()

    with pytest.raises(SystemExit):
        remove_file(module, str(path))

    assert "denied" in module.fail_args["msg"]
