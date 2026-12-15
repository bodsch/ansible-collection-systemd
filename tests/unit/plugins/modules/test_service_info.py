# -*- coding: utf-8 -*-
# Unit tests for the service_info module.
#
# SystemdClient is replaced by a fake, so neither D-Bus nor systemd is needed.

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import fnmatch
import re
from unittest import mock

import pytest

pytest.importorskip("dbus")

import ansible_collections.bodsch.systemd.plugins.modules.service_info as si  # noqa: E402
from ansible_collections.bodsch.systemd.plugins.module_utils.systemd import (  # noqa: E402
    SystemdError,
    UnitNotFoundError,
    UnitStatus,
)


class FakeModule:
    def __init__(self, **params):
        self.params = dict(
            name=None,
            use_regex=False,
            state="any",
            first_match=False,
            must_exist=False,
            include_templates=True,
            include_instances=True,
            scope="system",
            fields=None,
        )
        self.params.update(params)
        self.fail_args = None

    def log(self, *args, **kwargs):
        pass

    def fail_json(self, **kwargs):
        self.fail_args = kwargs
        raise SystemExit(kwargs.get("msg"))


class FakeClient:
    """
    Configurable SystemdClient stand-in; records match_units() calls.

    ``matches`` are the units systemd knows about. match_units() filters them
    exactly like SystemdClient.match_units() - patterns compiled with the given
    flags, applied with re.search, restricted to the given unit types. Do not
    simplify this to "return everything": the module's case handling and
    anchoring are decided by the patterns/flags it passes, and a fake that
    ignores them lets those promises go untested.
    """

    def __init__(self, file_states=None, props=None, matches=None):
        self.file_states = file_states or {}
        self.props = props or {}
        self.matches = matches or []
        self.match_calls = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_unit_file_state(self, name):
        if name not in self.file_states:
            raise UnitNotFoundError(f"GetUnitFileState({name})")
        return self.file_states[name]

    def get_unit_properties(self, name, keys=None):
        # like systemd: unknown units are loaded on demand as "not-found"
        return self.props.get(
            name,
            {
                "ActiveState": "inactive",
                "SubState": "dead",
                "LoadState": "not-found",
                "Description": name,
            },
        )

    def match_units(self, patterns, *, types, flags, include_inactive_files):
        self.match_calls.append(dict(patterns=list(patterns), types=set(types)))
        regexes = [re.compile(p, flags) for p in patterns]
        return [
            u
            for u in self.matches
            if u.kind in set(types) and any(r.search(u.name) for r in regexes)
        ]


def run(client, **params):
    module = FakeModule(**params)
    with mock.patch.object(si, "SystemdClient", lambda **kw: client):
        return si.ServiceInfo(module).run(), module


# ---------------------------------------------------------------------------
# fast path (single exact name)
# ---------------------------------------------------------------------------


def test_fast_path_unknown_unit_is_not_found():
    result, _unused = run(FakeClient(), name=["no-such-unit"])

    assert not result["found"]
    assert result["service"] is None


def test_fast_path_unknown_unit_fails_must_exist():
    with pytest.raises(SystemExit):
        run(FakeClient(), name=["no-such-unit"], must_exist=True)


def test_fast_path_unknown_unit_is_not_found_with_runtime_fields_only():
    result, _unused = run(FakeClient(), name=["no-such-unit"], fields=["active_state"])

    assert not result["found"]


def test_fast_path_running_unit_without_unit_file_is_found():
    # unit file deleted while the unit keeps running
    client = FakeClient(
        props={
            "ghost.service": {
                "ActiveState": "active",
                "SubState": "running",
                "LoadState": "not-found",
                "Description": "",
            }
        }
    )

    result, _unused = run(client, name=["ghost"])

    assert result["found"]
    assert result["service"]["active_state"] == "active"


def test_fast_path_name_only_field_finds_installed_unit():
    client = FakeClient(file_states={"ssh.service": "enabled"})

    result, _unused = run(client, name=["ssh"], fields=["name"])

    assert result["found"]
    assert result["service"] == {"name": "ssh.service"}


def test_fast_path_name_only_field_finds_transient_unit():
    # transient units (systemd-run) are loaded but have no unit file
    client = FakeClient(
        props={
            "run-u42.service": {
                "ActiveState": "active",
                "SubState": "running",
                "LoadState": "loaded",
                "Description": "",
            }
        }
    )

    result, _unused = run(client, name=["run-u42"], fields=["name"])

    assert result["found"]


@pytest.mark.parametrize("file_state", ["enabled", "linked", "alias"])
def test_fast_path_enabled_states(file_state):
    client = FakeClient(
        file_states={"ssh.service": file_state},
        props={
            "ssh.service": {
                "ActiveState": "active",
                "SubState": "running",
                "LoadState": "loaded",
                "Description": "OpenSSH",
            }
        },
    )

    result, _unused = run(client, name=["ssh"])

    assert result["service"]["is_enabled"] is True


# ---------------------------------------------------------------------------
# patterns
# ---------------------------------------------------------------------------


def test_glob_without_suffix_gets_service_appended():
    client = FakeClient()

    result, _unused = run(client, name=["php*-fpm", "nginx"])

    assert result["patterns_used"] == ["php*-fpm.service", "nginx.service"]
    assert client.match_calls[0]["types"] == {"service"}


def test_regex_is_passed_through_unchanged():
    client = FakeClient()
    pattern = r"^(nginx|caddy|apache2)\.service$"

    result, _unused = run(client, name=[pattern], use_regex=True)

    assert result["patterns_used"] == [pattern]
    assert client.match_calls[0]["patterns"] == [pattern]
    assert client.match_calls[0]["types"] == {"service"}


def test_regex_types_follow_the_suffixes_mentioned():
    client = FakeClient()

    run(client, name=[r"^backup-.*\.timer$", r"^backup-.*\.service$"], use_regex=True)

    assert client.match_calls[0]["types"] == {"timer", "service"}


def test_regex_without_suffix_defaults_to_services():
    client = FakeClient()

    run(client, name=["nginx"], use_regex=True)

    assert client.match_calls[0]["types"] == {"service"}


def test_regex_result_is_found():
    unit = UnitStatus(
        name="nginx.service",
        kind="service",
        description="nginx",
        active_state="active",
        sub_state="running",
        unit_file_state="enabled",
        load_state="loaded",
        is_enabled=True,
        is_masked=False,
    )

    result, _unused = run(
        FakeClient(matches=[unit]), name=[r"^(nginx|caddy)\.service$"], use_regex=True
    )

    assert result["count"] == 1
    assert result["service"]["name"] == "nginx.service"


# ---------------------------------------------------------------------------
# fields
# ---------------------------------------------------------------------------


def test_fields_all_combined_with_other_fields_returns_everything():
    module = FakeModule(name=["ssh"], fields=["all", "name"])

    assert si.ServiceInfo(module).fields == si.ServiceInfo.ALL_FIELDS


def test_fields_argspec_declares_documented_choices():
    captured = {}

    class _Stop(Exception):
        pass

    def fake_module(argument_spec, **kwargs):
        captured.update(argument_spec)
        raise _Stop

    with mock.patch.object(si, "AnsibleModule", fake_module):
        with pytest.raises(_Stop):
            si.main()

    assert set(captured["fields"]["choices"]) == set(si.ServiceInfo.ALL_FIELDS) | {"all"}


# ---------------------------------------------------------------------------
# errors
# ---------------------------------------------------------------------------


def test_connection_error_is_reported_as_dbus_error():
    def broken_client(**kwargs):
        raise SystemdError("user manager bus not found")

    module = FakeModule(name=["ssh"], scope="user")

    with mock.patch.object(si, "SystemdClient", broken_client):
        with pytest.raises(SystemExit):
            si.ServiceInfo(module).run()

    assert module.fail_args["msg"].startswith("Cannot query systemd via D-Bus")
    assert "user manager bus not found" in module.fail_args["msg"]


# ---------------------------------------------------------------------------
# case handling: an exact name behaves like a glob without wildcards
# ---------------------------------------------------------------------------


def _ssh_unit():
    return UnitStatus(
        name="ssh.service",
        kind="service",
        description="OpenSSH",
        active_state="active",
        sub_state="running",
        unit_file_state="enabled",
        load_state="loaded",
        is_enabled=True,
        is_masked=False,
    )


def test_exact_name_is_case_insensitive_like_a_glob():
    client = FakeClient(matches=[_ssh_unit()])

    exact, _unused = run(client, name=["SSH"])
    glob, _unused = run(FakeClient(matches=[_ssh_unit()]), name=["SS[H]"])

    assert exact["found"] and exact["service"]["name"] == "ssh.service"
    assert exact["services"] == glob["services"]


def test_exact_name_hit_does_not_need_the_match_path():
    client = FakeClient(
        file_states={"ssh.service": "enabled"},
        props={
            "ssh.service": {
                "ActiveState": "active",
                "SubState": "running",
                "LoadState": "loaded",
                "Description": "OpenSSH",
            }
        },
    )

    result, _unused = run(client, name=["ssh"])

    assert result["found"]
    assert client.match_calls == []


def test_exact_name_miss_falls_back_to_case_insensitive_match():
    client = FakeClient()

    result, _unused = run(client, name=["no-such-unit"])

    assert not result["found"]
    # fnmatch.translate() output differs between Python versions (\Z vs \z)
    expected = r"\A" + fnmatch.translate("no-such-unit.service")
    assert client.match_calls == [{"patterns": [expected], "types": {"service"}}]


def test_glob_matching_is_case_insensitive():
    # "Names and globs are matched case-insensitively"
    result, _module = run(FakeClient(matches=[_ssh_unit()]), name=["SSH*"])

    assert result["found"] and result["service"]["name"] == "ssh.service"


def test_regex_matching_is_case_sensitive():
    # use_regex passes the pattern through unchanged - no implicit IGNORECASE
    result, _module = run(FakeClient(matches=[_ssh_unit()]), name=[r"^SSH\.service$"], use_regex=True)

    assert not result["found"]
