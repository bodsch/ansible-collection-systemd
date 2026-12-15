# -*- coding: utf-8 -*-
# Unit tests for the collection's filter plugins.

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import copy

import pytest

from ansible_collections.bodsch.systemd.plugins.filter.lists import (
    FilterModule as ListFilters,
)
from ansible_collections.bodsch.systemd.plugins.filter.systemd import (
    FilterModule as SystemdFilters,
)

valid_list = ListFilters().filters()["valid_list"]
service = SystemdFilters().filters()["service"]

SLEEP_STATES = ["mem", "disk", "standby", "freeze"]


# ---------------------------------------------------------------------------
# valid_list - order matters: systemd-sleep tries the values in turn
# ---------------------------------------------------------------------------


def test_valid_list_keeps_the_callers_order():
    assert valid_list(["freeze", "mem"], SLEEP_STATES) == ["freeze", "mem"]
    assert valid_list(["mem", "freeze"], SLEEP_STATES) == ["mem", "freeze"]


def test_valid_list_drops_unknown_and_duplicate_values():
    assert valid_list(["mem", "bogus", "mem", "disk"], SLEEP_STATES) == ["mem", "disk"]


def test_valid_list_does_not_modify_its_arguments():
    data = ["mem", "disk"]
    valid = list(SLEEP_STATES)

    valid_list(data, valid)

    assert data == ["mem", "disk"]
    assert valid == SLEEP_STATES


@pytest.mark.parametrize("data,expected", [("mem", ["mem"]), ("mem freeze", ["mem", "freeze"]), (None, []), ({}, [])])
def test_valid_list_accepts_strings(data, expected):
    assert valid_list(data, SLEEP_STATES) == expected


# ---------------------------------------------------------------------------
# service - looks up a unit in ansible_facts.services
# ---------------------------------------------------------------------------

SERVICES = {
    "php7.4-fpm.service": {"name": "php7.4-fpm.service", "state": "stopped", "status": "disabled"},
    "php8.2-fpm.service": {"name": "php8.2-fpm.service", "state": "running", "status": "enabled"},
    "nginx.service": {"name": "nginx.service", "state": "running", "status": "enabled"},
}


def test_service_returns_the_name_without_suffix():
    assert service(SERVICES, "nginx") == "nginx"


def test_service_returns_the_first_match_in_the_wanted_state():
    # php7.4-fpm matches first but is stopped
    assert service(SERVICES, "php") == "php8.2-fpm"


def test_service_with_other_state():
    assert service(SERVICES, "php", state="stopped") == "php7.4-fpm"


def test_service_without_match_returns_empty_string():
    assert service(SERVICES, "apache2") == ""


def test_service_does_not_modify_the_facts():
    facts = copy.deepcopy(SERVICES)

    service(facts, "php")

    assert facts == SERVICES


# ---------------------------------------------------------------------------
# service_settings - merge role defaults with user settings for a service
# ---------------------------------------------------------------------------

service_settings = SystemdFilters().filters()["service_settings"]

DEFAULTS = {"service": "systemd-homed", "enabled": True}


def test_service_settings_defaults_only():
    assert service_settings({}, DEFAULTS) == {
        "service": "systemd-homed",
        "enabled": True,
        "state": "started",
    }


def test_service_settings_none_counts_as_empty():
    assert service_settings(None, DEFAULTS)["state"] == "started"


def test_disabling_also_stops_the_service():
    # only "enabled: false" is set - a disabled but running service is not
    # what anyone means by "switch it off"
    assert service_settings({"enabled": False}, DEFAULTS) == {
        "service": "systemd-homed",
        "enabled": False,
        "state": "stopped",
    }


def test_explicit_state_wins():
    result = service_settings({"enabled": False, "state": "started"}, DEFAULTS)

    assert (result["enabled"], result["state"]) == (False, "started")


def test_state_only_keeps_enabled_from_defaults():
    result = service_settings({"state": "stopped"}, DEFAULTS)

    assert (result["enabled"], result["state"]) == (True, "stopped")


def test_defaults_state_is_used_when_the_user_sets_nothing():
    defaults = {"service": "foo", "enabled": True, "state": "stopped"}

    assert service_settings({}, defaults)["state"] == "stopped"


def test_user_enabled_overrides_a_state_from_the_defaults():
    defaults = {"service": "foo", "enabled": True, "state": "started"}

    assert service_settings({"enabled": False}, defaults)["state"] == "stopped"


@pytest.mark.parametrize("value,expected", [("no", False), ("yes", True), ("false", False), (0, False), (1, True)])
def test_enabled_accepts_ansible_booleans(value, expected):
    result = service_settings({"enabled": value}, DEFAULTS)

    assert result["enabled"] is expected
    assert result["state"] == ("started" if expected else "stopped")


def test_enabled_defaults_to_true_without_any_setting():
    assert service_settings({}, {"service": "foo"}) == {
        "service": "foo",
        "enabled": True,
        "state": "started",
    }


def test_service_settings_does_not_modify_its_arguments():
    custom, defaults = {"enabled": False}, dict(DEFAULTS)

    service_settings(custom, defaults)

    assert custom == {"enabled": False}
    assert defaults == DEFAULTS


@pytest.mark.parametrize("custom", ["systemd-homed", ["enabled"], 42])
def test_service_settings_rejects_non_dicts(custom):
    from ansible.errors import AnsibleFilterError

    with pytest.raises(AnsibleFilterError):
        service_settings(custom, DEFAULTS)


def test_service_settings_rejects_invalid_enabled():
    from ansible.errors import AnsibleFilterError

    with pytest.raises(AnsibleFilterError):
        service_settings({"enabled": "maybe"}, DEFAULTS)
