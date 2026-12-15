# -*- coding: utf-8 -*-
# Unit tests for plugins/module_utils/validator.py (SystemdValidator).

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import pytest

from ansible_collections.bodsch.systemd.plugins.module_utils import validator as v
from ansible_collections.bodsch.systemd.plugins.module_utils.validator import (
    SystemdValidator,
)


class FakeModule:
    """run_command answers like `systemd-analyze timespan`: rc=0 for valid spans."""

    VALID = {"5min", "1h 30min", "12h", "0"}

    def __init__(self):
        self.commands = []
        self.fail_args = None

    def log(self, *args, **kwargs):
        pass

    def run_command(self, args, check_rc=False):
        self.commands.append(args)
        return (0, "ok", "") if args[-1] in self.VALID else (1, "", "Failed to parse")

    def fail_json(self, **kwargs):
        self.fail_args = kwargs
        raise SystemExit(kwargs.get("msg"))


def make(**kwargs):
    module = FakeModule()
    return SystemdValidator(module, **kwargs), module


# --- timespans -----------------------------------------------------------------


@pytest.mark.parametrize("value,expected", [(30, "30s"), (0, "0s"), ("5min", "5min"), (" 12h ", "12h")])
def test_valid_timespans(value, expected):
    validator, _unused = make()

    assert validator.validate_timespan(value, "x") == (True, expected)


@pytest.mark.parametrize("value", [None, "", "   ", True, False, 1.5, ["5min"], "soon"])
def test_invalid_timespans(value):
    validator, _unused = make()

    ok, msg = validator.validate_timespan(value, "x")

    assert ok is False and msg


def test_timespans_are_checked_with_systemd_analyze():
    validator, module = make()

    validator.validate_timespan("1h 30min", "x")

    assert module.commands == [["systemd-analyze", "timespan", "1h 30min"]]


def test_without_validation_only_a_minimal_check_runs():
    validator, module = make(validate_timespans=False)

    assert validator.validate_timespan("soon", "x") == (True, "soon")
    assert module.commands == []


def test_commands_always_go_through_run_command():
    # no subprocess fallback: the module's run_command is the only path
    assert not hasattr(v, "subprocess")


# --- section mapping ---------------------------------------------------------------


def test_timer_options_are_mapped_and_normalized():
    validator, _unused = make()

    result = validator.validate_timer_options(
        {"persistent": True, "randomized_delay_sec": "5min", "OnBootSec": 30, "Unit": None}
    )

    assert result == {"Persistent": "true", "RandomizedDelaySec": "5min", "OnBootSec": "30s"}


def test_invalid_timer_timespan_fails():
    validator, module = make()

    with pytest.raises(SystemExit):
        validator.validate_timer_options({"accuracy_sec": "soon"})

    assert "accuracy_sec" in module.fail_args["msg"]


def test_unit_and_install_options_are_mapped():
    validator, _unused = make()

    assert validator.validate_unit_options({"description": "x", "after": ["a.service"]}) == {
        "Description": "x",
        "After": ["a.service"],
    }
    assert validator.validate_install_options({"wanted_by": "timers.target"}) == {
        "WantedBy": "timers.target"
    }


@pytest.mark.parametrize(
    "method,options",
    [
        ("validate_unit_options", {"NoSuchKey": "x"}),
        ("validate_timer_options", {"NoSuchKey": "x"}),
        ("validate_install_options", {"NoSuchKey": "x"}),
    ],
)
def test_strict_mode_rejects_unknown_keys(method, options):
    validator, module = make(strict_unit=True, strict_timer=True, strict_install=True)

    with pytest.raises(SystemExit):
        getattr(validator, method)(options)

    assert module.fail_args["invalid_keys"] == ["NoSuchKey"]
