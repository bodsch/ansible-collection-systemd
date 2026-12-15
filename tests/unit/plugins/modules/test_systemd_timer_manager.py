# -*- coding: utf-8 -*-
# systemd_timer: the promises about the service manager - enable / disable,
# daemon-reload, check mode and the user scope transport.
#
# Only the transport is faked (the D-Bus client class for scope=system,
# run_command for scope=user); apply_enabled() and the absent flow run for real.

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import importlib.util
import os
import sys

import pytest

from ansible_collections.bodsch.systemd.plugins.module_utils.systemd import (
    SystemdError,
    UnitNotFoundError,
)
from ansible_collections.bodsch.systemd.plugins.modules.systemd_timer import (
    SystemdTimer,
)


class FakeModule:
    def __init__(self, params, check_mode=False, commands=None):
        self.params = params
        self.check_mode = check_mode
        self._diff = False
        self.fail_args = None
        self.warnings = []
        # scope=user: "systemctl ..." answers, keyed by the sub-command
        self.command_answers = commands or {}
        self.commands = []

    def log(self, *args, **kwargs):
        pass

    def warn(self, msg):
        self.warnings.append(msg)

    def set_owner_if_different(self, path, owner, changed):
        return changed

    def set_group_if_different(self, path, group, changed):
        return changed

    def set_mode_if_different(self, path, mode, changed):
        return changed

    def get_bin_path(self, name, required=False):
        return f"/usr/bin/{name}"

    def run_command(self, cmd, check_rc=False):
        self.commands.append(cmd)
        sub = next(a for a in cmd[1:] if not a.startswith("-"))
        return self.command_answers.get(sub, (0, "", ""))

    def fail_json(self, **kwargs):
        self.fail_args = kwargs
        raise SystemExit(kwargs.get("msg"))


class FakeSystemdClient:
    """
    Stand-in for SystemdClient(user_manager=False) as strict as systemd:
    an unknown unit raises UnitNotFoundError for every call (verified against
    the real bus: GetUnitFileState answers FileNotFound).
    """

    states = {}
    calls = []

    def __init__(self, user_manager=False):
        assert user_manager is False

    def get_unit_file_state(self, unit):
        FakeSystemdClient.calls.append(("state", unit))
        if unit not in self.states:
            raise UnitNotFoundError(unit)
        return self.states[unit]

    def enable(self, units):
        FakeSystemdClient.calls.append(("enable", tuple(units)))
        if units[0] not in self.states:
            raise UnitNotFoundError(units[0])
        self.states[units[0]] = "enabled"
        return True, []

    def disable(self, units):
        FakeSystemdClient.calls.append(("disable", tuple(units)))
        if units[0] not in self.states:
            raise UnitNotFoundError(units[0])
        self.states[units[0]] = "disabled"
        return []

    def daemon_reload(self):
        FakeSystemdClient.calls.append(("daemon-reload",))

    def close(self):
        pass


@pytest.fixture
def system_manager(monkeypatch):
    FakeSystemdClient.states = {}
    FakeSystemdClient.calls = []
    monkeypatch.setattr(
        SystemdTimer,
        "_load_systemd",
        lambda self: (FakeSystemdClient, SystemdError, UnitNotFoundError),
    )
    return FakeSystemdClient


def params(tmp_path, **overrides):
    p = dict(
        name="backup",
        description=None,
        state="present",
        enabled=None,
        daemon_reload=True,
        scope="system",
        user=None,
        path=str(tmp_path),
        unit={"Description": "backup"},
        timer=None,
        timer_validation=False,
        install={"WantedBy": "timers.target"},
        schedule={"hour": 2},
        schedules=None,
        owner="root",
        group="root",
        mode="0644",
    )
    p.update(overrides)
    return p


def run(tmp_path, check_mode=False, commands=None, **overrides):
    module = FakeModule(params(tmp_path, **overrides), check_mode, commands)
    return SystemdTimer(module).run(), module


# ---------------------------------------------------------------------------
# enabled (scope=system, D-Bus)
# ---------------------------------------------------------------------------


def test_enabled_null_never_touches_the_enable_state(tmp_path, system_manager):
    # "C(null) means the enable state is not changed"
    system_manager.states["backup.timer"] = "disabled"

    result, _module = run(tmp_path, enabled=None)

    assert ("state", "backup.timer") not in system_manager.calls
    assert not any(c[0] in ("enable", "disable") for c in system_manager.calls)
    assert "enabled" not in result


def test_enable_a_disabled_timer(tmp_path, system_manager):
    system_manager.states["backup.timer"] = "disabled"

    result, _module = run(tmp_path, enabled=True, daemon_reload=False)

    assert ("enable", ("backup.timer",)) in system_manager.calls
    assert result["changed"] and result["enabled"] is True


def test_enable_is_idempotent(tmp_path, system_manager):
    system_manager.states["backup.timer"] = "disabled"
    run(tmp_path, enabled=True)
    system_manager.calls.clear()

    result, _module = run(tmp_path, enabled=True)

    assert not result["changed"]
    assert not any(c[0] == "enable" for c in system_manager.calls)


@pytest.mark.parametrize("state", ["static", "indirect", "generated"])
def test_units_without_install_information_count_as_enabled(tmp_path, system_manager, state):
    system_manager.states["backup.timer"] = state
    run(tmp_path)  # file already in place
    system_manager.calls.clear()

    result, _module = run(tmp_path, enabled=True)

    assert not result["changed"]
    assert not any(c[0] == "enable" for c in system_manager.calls)


def test_disable_an_enabled_timer(tmp_path, system_manager):
    system_manager.states["backup.timer"] = "enabled"

    result, _module = run(tmp_path, enabled=False, daemon_reload=False)

    assert ("disable", ("backup.timer",)) in system_manager.calls
    assert result["changed"]


def test_check_mode_reports_enable_without_doing_it(tmp_path, system_manager):
    system_manager.states["backup.timer"] = "disabled"
    run(tmp_path)  # file already in place, unchanged in check mode
    system_manager.calls.clear()

    result, _module = run(tmp_path, check_mode=True, enabled=True)

    assert result["changed"]
    assert not any(c[0] in ("enable", "daemon-reload") for c in system_manager.calls)
    assert system_manager.states["backup.timer"] == "disabled"


def test_enable_failure_fails_the_task(tmp_path, system_manager):
    # the unit is unknown to systemd: enabling must fail, not report success
    with pytest.raises(SystemExit):
        run(tmp_path, enabled=True, daemon_reload=False)


def test_daemon_reload_runs_before_enable(tmp_path, system_manager):
    system_manager.states["backup.timer"] = "disabled"

    run(tmp_path, enabled=True)

    kinds = [c[0] for c in system_manager.calls]
    assert kinds.index("daemon-reload") < kinds.index("enable")


# ---------------------------------------------------------------------------
# state=absent
# ---------------------------------------------------------------------------


def test_absent_with_enabled_false_disables_before_removing(tmp_path, system_manager):
    run(tmp_path)
    system_manager.states["backup.timer"] = "enabled"
    system_manager.calls.clear()

    result, _module = run(tmp_path, state="absent", enabled=False)

    kinds = [c[0] for c in system_manager.calls]
    assert kinds == ["state", "disable", "daemon-reload"]
    assert result["changed"]
    assert not os.path.exists(tmp_path / "backup.timer")


def test_plain_absent_never_queries_the_manager_for_enablement(tmp_path, system_manager):
    run(tmp_path)
    system_manager.states["backup.timer"] = "enabled"
    system_manager.calls.clear()

    run(tmp_path, state="absent")

    assert [c[0] for c in system_manager.calls] == ["daemon-reload"]


def test_absent_disable_failure_only_warns(tmp_path, system_manager, monkeypatch):
    run(tmp_path)
    system_manager.states["backup.timer"] = "enabled"

    def broken_disable(self, units):
        raise SystemdError("access denied")

    monkeypatch.setattr(FakeSystemdClient, "disable", broken_disable)

    result, module = run(tmp_path, state="absent", enabled=False)

    assert result["changed"]
    assert module.warnings and "access denied" in module.warnings[0]
    assert not os.path.exists(tmp_path / "backup.timer")


# ---------------------------------------------------------------------------
# scope=user: systemctl --user --machine=<user>@.host
# ---------------------------------------------------------------------------


@pytest.fixture
def alice(monkeypatch, tmp_path):
    import ansible_collections.bodsch.systemd.plugins.module_utils.unit_files as uf

    class _PW:
        pw_dir = str(tmp_path / "home")
        pw_gid = 1000

    class _GR:
        gr_name = "alice"

    monkeypatch.setattr(uf.pwd, "getpwnam", lambda name: _PW())
    monkeypatch.setattr(uf.grp, "getgrgid", lambda gid: _GR())


def test_user_scope_talks_to_the_users_manager(tmp_path, alice):
    answers = {"is-enabled": (1, "disabled\n", "")}

    result, module = run(
        tmp_path, scope="user", user="alice", path=None, enabled=True, commands=answers
    )

    prefix = ["/usr/bin/systemctl", "--user", "--machine=alice@.host"]
    assert module.commands == [
        prefix + ["daemon-reload"],
        prefix + ["is-enabled", "backup.timer"],
        prefix + ["enable", "backup.timer"],
    ]
    assert result["changed"]
    assert os.path.exists(tmp_path / "home" / ".config" / "systemd" / "user" / "backup.timer")


def test_user_scope_reload_failure_fails_with_the_reason(tmp_path, alice):
    answers = {"daemon-reload": (1, "", "Failed to connect to bus: No medium found\n")}

    with pytest.raises(SystemExit) as exc:
        run(tmp_path, scope="user", user="alice", path=None, commands=answers)

    assert "Failed to connect to bus" in str(exc.value)


# ---------------------------------------------------------------------------
# python3-dbus is only needed for the manager (README)
# ---------------------------------------------------------------------------


@pytest.fixture
def without_dbus(monkeypatch):
    """Make module_utils.systemd behave as on a host without python3-dbus."""
    for name in ("dbus", "dbus.bus", "dbus.exceptions", "dbus.mainloop", "dbus.mainloop.glib"):
        monkeypatch.setitem(sys.modules, name, None)

    import ansible_collections.bodsch.systemd.plugins.module_utils.systemd as sd

    spec = importlib.util.spec_from_file_location(sd.__name__, sd.__file__)
    nodbus = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, sd.__name__, nodbus)
    spec.loader.exec_module(nodbus)
    assert nodbus.HAS_DBUS is False
    return nodbus


def test_rendering_does_not_need_dbus(tmp_path, without_dbus):
    result, _module = run(tmp_path, daemon_reload=False, enabled=None)

    assert result["changed"]
    assert os.path.exists(tmp_path / "backup.timer")


def test_daemon_reload_without_dbus_fails_with_a_clear_message(tmp_path, without_dbus):
    with pytest.raises(SystemExit) as exc:
        run(tmp_path, daemon_reload=True)

    assert "python3-dbus" in str(exc.value)
