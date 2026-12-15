# -*- coding: utf-8 -*-
# Unit tests for plugins/module_utils/helper.py.

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import pytest

from ansible_collections.bodsch.systemd.plugins.module_utils import helper


class FailModule:
    def __init__(self):
        self.fail_args = None

    def fail_json(self, **kwargs):
        self.fail_args = kwargs
        raise SystemExit(kwargs.get("msg"))


# ---------------------------------------------------------------------------
# normalize_weekday_token - the result must be accepted by systemd
# (verified with `systemd-analyze calendar`: names and Mon..Fri ranges are
# valid, numeric weekdays are not)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "token,expected",
    [
        ("Mon", "Mon"),
        ("monday", "Mon"),
        ("THU", "Thu"),
        (1, "Mon"),
        ("1", "Mon"),
        ("5", "Fri"),
        ("7", "Sun"),
        ("0", "Sun"),
        ("Mon..Fri", "Mon..Fri"),
        ("monday..friday", "Mon..Fri"),
        ("1..5", "Mon..Fri"),
        (" Sat..Sun ", "Sat..Sun"),
        ("Mon,Fri", "Mon,Fri"),
        ("1,3", "Mon,Wed"),
        ("Mon..Wed,Fri", "Mon..Wed,Fri"),
    ],
)
def test_weekday_tokens_are_normalized_to_systemd_names(token, expected):
    assert helper.normalize_weekday_token(token) == expected


@pytest.mark.parametrize(
    "token", ["", "8", "-1", "Funday", "Mon..", "..Fri", "Mon..Funday", "Mon,,Fri", "Mon..Wed..Fri"]
)
def test_invalid_weekday_tokens_raise(token):
    with pytest.raises(ValueError):
        helper.normalize_weekday_token(token)


def test_invalid_weekday_token_uses_fail_json():
    module = FailModule()

    with pytest.raises(SystemExit):
        helper.normalize_weekday_token("Funday", module)

    assert module.fail_args["value"] == "Funday"


# ---------------------------------------------------------------------------
# other helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "key,expected",
    [
        ("randomized_delay_sec", "RandomizedDelaySec"),
        ("on_unit_active_sec", "OnUnitActiveSec"),
        ("WantedBy", "WantedBy"),
        ("", ""),
    ],
)
def test_snake_to_systemd(key, expected):
    assert helper.snake_to_systemd(key) == expected


@pytest.mark.parametrize(
    "value,expected",
    [(True, "true"), (False, "false"), ("yes", "yes"), (5, "5")],
)
def test_bool_to_systemd(value, expected):
    assert helper.bool_to_systemd(value) == expected


@pytest.mark.parametrize(
    "value,pad,expected",
    [
        (None, 2, "*"),
        (5, 2, "05"),
        (5, None, "5"),
        ("*/15", 2, "*/15"),
        ([1, 15, "*/2"], 2, "01,15,*/2"),
    ],
)
def test_timer_component(value, pad, expected):
    assert helper.timer_component(value, default="*", pad_width=pad) == expected


def test_unused_normalize_list_or_scalar_is_gone():
    assert not hasattr(helper, "normalize_list_or_scalar")
