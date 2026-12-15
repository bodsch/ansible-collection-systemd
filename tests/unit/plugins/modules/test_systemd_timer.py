# -*- coding: utf-8 -*-
# Unit tests for the pure helpers of the systemd_timer module.
#
# build_calendar_spec() is tested without touching systemd, D-Bus or the
# filesystem; the run() tests render into tmp_path with daemon_reload and
# enabled stubbed out. Scope resolution and file handling are tested in
# tests/unit/plugins/module_utils/test_unit_files.py. Run with:
#
#   ansible-test units tests/unit/plugins/modules/test_systemd_timer.py
#
# or directly with pytest (collection must be importable):
#
#   PYTHONPATH=/path/to/collections python3 -m pytest \
#       tests/unit/plugins/modules/test_systemd_timer.py

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import os
import stat

import pytest

from ansible_collections.bodsch.systemd.plugins.modules.systemd_timer import (
    SystemdTimer,
)


class FakeModule:
    """Minimal AnsibleModule stand-in for testing pure helpers."""

    def __init__(self):
        self.fail_args = None

    def log(self, *args, **kwargs):
        pass

    def fail_json(self, **kwargs):
        # mirror AnsibleModule.fail_json by aborting control flow
        self.fail_args = kwargs
        raise SystemExit(kwargs.get("msg", "fail_json"))


def make_timer():
    """Create a SystemdTimer instance without running __init__."""
    timer = SystemdTimer.__new__(SystemdTimer)
    timer.module = FakeModule()
    return timer


# ---------------------------------------------------------------------------
# build_calendar_spec
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "schedule,expected",
    [
        ({"raw": "*-*-* 00/12:00:00"}, "*-*-* 00/12:00:00"),
        ({"special": "daily"}, "daily"),
        ({"hour": 2, "minute": 58}, "*-*-* 02:58:00"),
        ({"hour": 2, "minute": 58, "second": 30}, "*-*-* 02:58:30"),
        ({"weekday": "Mon", "hour": 2, "minute": 58}, "Mon *-*-* 02:58:00"),
        ({"weekday": ["Mon", "Thu"], "hour": 2}, "Mon,Thu *-*-* 02:*:00"),
        ({"month": 3, "day": 15}, "*-03-15 *:*:00"),
    ],
)
def test_build_calendar_spec(schedule, expected):
    timer = make_timer()
    assert timer.build_calendar_spec(schedule) == expected


def test_build_calendar_spec_empty_returns_none():
    timer = make_timer()
    assert timer.build_calendar_spec({}) is None


# ---------------------------------------------------------------------------
# run(): file handling, diff and daemon-reload
# ---------------------------------------------------------------------------


class RunModule(FakeModule):
    """FakeModule with params, check/diff mode and real mode handling."""

    def __init__(self, params, check_mode=False, diff=False):
        super().__init__()
        self.params = params
        self.check_mode = check_mode
        self._diff = diff

    def warn(self, msg):
        pass

    def set_owner_if_different(self, path, owner, changed):
        return changed

    def set_group_if_different(self, path, group, changed):
        return changed

    def set_mode_if_different(self, path, mode, changed):
        wanted = int(mode, 8)
        if stat.S_IMODE(os.stat(path).st_mode) == wanted:
            return changed
        if not self.check_mode:
            os.chmod(path, wanted)
        return True


@pytest.fixture
def timer_env(tmp_path, monkeypatch):
    """Returns (timer_path, run(**overrides) -> (result, reload_calls))."""
    reloads = []
    monkeypatch.setattr(
        SystemdTimer, "systemd_daemon_reload", lambda self: reloads.append(1)
    )

    def run(check_mode=False, diff=False, **overrides):
        params = dict(
            name="probe",
            description=None,
            state="present",
            enabled=None,
            daemon_reload=True,
            scope="system",
            user=None,
            path=str(tmp_path),
            unit={"Description": "probe"},
            timer=None,
            timer_validation=False,
            install=None,
            schedule={"hour": 2},
            schedules=None,
            owner="root",
            group="root",
            mode="0644",
        )
        params.update(overrides)
        reloads.clear()
        result = SystemdTimer(RunModule(params, check_mode, diff)).run()
        return result, len(reloads)

    return str(tmp_path / "probe.timer"), run


def test_run_diff_has_before_and_after_on_top_level(timer_env):
    path, run = timer_env

    result, _unused = run(diff=True)

    assert set(result["diff"]) == {"before", "after"}
    assert result["diff"]["before"] == ""
    with open(path) as fh:
        assert result["diff"]["after"] == fh.read()


def test_run_diff_only_in_diff_mode(timer_env):
    _unused, run = timer_env

    result, _unused = run(diff=False)

    assert "diff" not in result


def test_run_no_diff_without_content_change(timer_env):
    _unused, run = timer_env
    run()

    result, _unused = run(diff=True)

    assert not result["changed"]
    assert "diff" not in result


def test_run_applies_mode_change_without_content_change(timer_env):
    path, run = timer_env
    run()

    result, reloads = run(mode="0600")

    assert result["changed"]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # file attributes are irrelevant to the service manager
    assert reloads == 0


def test_run_reloads_daemon_only_on_content_change(timer_env):
    _unused, run = timer_env

    _unused, first = run()
    _unused, again = run()
    _unused, changed = run(schedule={"hour": 3})

    assert (first, again, changed) == (1, 0, 1)


def test_run_check_mode_writes_nothing_and_does_not_reload(timer_env):
    path, run = timer_env

    result, reloads = run(check_mode=True)

    assert result["changed"]
    assert not os.path.exists(path)
    assert reloads == 0


def test_run_absent_removes_file_and_reloads(timer_env):
    path, run = timer_env
    run()

    result, reloads = run(state="absent")

    assert result["changed"] and reloads == 1
    assert not os.path.exists(path)


def test_run_renders_booleans_lower_case_in_every_section(timer_env):
    path, run = timer_env

    run(unit={"Description": "probe", "RefuseManualStart": True}, install={"WantedBy": "timers.target", "Also": False})

    with open(path) as fh:
        content = fh.read()
    assert "RefuseManualStart = true" in content
    assert "Also = false" in content
    assert "True" not in content and "False" not in content
