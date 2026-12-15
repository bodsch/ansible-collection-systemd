# -*- coding: utf-8 -*-
# Unit tests for the networkd_profile / networkd_profiles modules and the
# networkd validator. Everything runs below tmp_path; networkctl, journalctl
# and systemctl are never executed.

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import os
import stat

import pytest

import ansible_collections.bodsch.systemd.plugins.modules.networkd_profile as npf
import ansible_collections.bodsch.systemd.plugins.modules.networkd_profiles as nps
from ansible_collections.bodsch.systemd.plugins.module_utils.networkd.validator import (
    NetworkdValidator,
)


class FakeModule:
    def __init__(self, params, check_mode=False, diff=False):
        self.params = params
        self.check_mode = check_mode
        self._diff = diff
        self.fail_args = None
        self.warnings = []

    def log(self, *args, **kwargs):
        pass

    def warn(self, msg):
        self.warnings.append(msg)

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

    def get_bin_path(self, name, required=False):
        return f"/usr/bin/{name}"

    def fail_json(self, **kwargs):
        self.fail_args = kwargs
        raise SystemExit(kwargs.get("msg"))


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


NETWORK = {
    "Match": {"Name": "eth0"},
    "Network": {"DHCP": False, "DNS": ["1.1.1.1", "9.9.9.9"]},
    "Address": [{"Address": "192.0.2.1/24"}, {"Address": "192.0.2.2/24"}],
}


# ---------------------------------------------------------------------------
# networkd_profile (single file)
# ---------------------------------------------------------------------------


def run_profile(tmp_path, check_mode=False, diff=False, **params):
    p = dict(
        name="eth0",
        profile_type="network",
        state="present",
        description=None,
        config=NETWORK,
        directory=str(tmp_path / "network"),
        mode="0644",
    )
    p.update(params)
    module = FakeModule(p, check_mode=check_mode, diff=diff)
    return npf.NetworkdProfile(module).run(), module


def test_profile_renders_repeated_sections(tmp_path):
    result, _unused = run_profile(tmp_path)

    content = (tmp_path / "network" / "eth0.network").read_text()
    assert result["changed"]
    assert content.count("[Address]") == 2
    assert "DNS=1.1.1.1\nDNS=9.9.9.9" in content
    assert "DHCP=false" in content


def test_profile_is_idempotent(tmp_path):
    run_profile(tmp_path)
    result, _unused = run_profile(tmp_path)

    assert not result["changed"]
    assert result["msg"] == "Profile is unchanged."


def test_profile_applies_mode_without_content_change(tmp_path):
    run_profile(tmp_path)

    result, _unused = run_profile(tmp_path, mode="0600")

    assert result["changed"]
    assert _mode(tmp_path / "network" / "eth0.network") == 0o600


def test_profile_does_not_touch_existing_directory_mode(tmp_path):
    directory = tmp_path / "network"
    directory.mkdir()
    directory.chmod(0o750)

    run_profile(tmp_path)

    assert _mode(directory) == 0o750


def test_profile_creates_missing_directory_with_0755(tmp_path):
    run_profile(tmp_path, directory=str(tmp_path / "a" / "network"))

    assert _mode(tmp_path / "a" / "network") == 0o755


def test_profile_check_mode_writes_nothing(tmp_path):
    result, _unused = run_profile(tmp_path, check_mode=True)

    assert result["changed"]
    assert result["msg"] == "Profile would be created."
    assert not (tmp_path / "network").exists()


def test_profile_diff(tmp_path):
    result, _unused = run_profile(tmp_path, diff=True)

    path = tmp_path / "network" / "eth0.network"
    assert result["diff"] == dict(before="", after=path.read_text())


def test_profile_absent_removes_file(tmp_path):
    run_profile(tmp_path)

    result, _unused = run_profile(tmp_path, state="absent")

    assert result["changed"]
    assert not (tmp_path / "network" / "eth0.network").exists()


@pytest.mark.parametrize("name", ["", "../evil", "a/b", ".."])
def test_profile_rejects_invalid_names(tmp_path, name):
    with pytest.raises(SystemExit):
        run_profile(tmp_path, name=name)


def test_profile_rejects_invalid_section_shape(tmp_path):
    with pytest.raises(SystemExit) as exc:
        run_profile(tmp_path, config={"Match": "eth0"})

    assert "Match" in str(exc.value)


# ---------------------------------------------------------------------------
# networkd_profiles (batch)
# ---------------------------------------------------------------------------


def run_profiles(tmp_path, profiles, check_mode=False, diff=False, **params):
    p = dict(
        profiles=profiles,
        directory=str(tmp_path / "network"),
        mode="0644",
        purge=False,
        validate=False,
        validate_strict=False,
        validate_timeout=30,
    )
    p.update(params)
    module = FakeModule(p, check_mode=check_mode, diff=diff)
    return nps.NetworkdProfiles(module).run(), module


BATCH = {
    "network": {"eth0": {"config": NETWORK}},
    "netdev": {"br0": {"config": {"NetDev": {"Name": "br0", "Kind": "bridge"}}}},
}


def test_profiles_write_and_are_idempotent(tmp_path):
    first, _unused = run_profiles(tmp_path, BATCH)
    second, _unused = run_profiles(tmp_path, BATCH)

    assert first["changed"] and not second["changed"]
    assert sorted(os.listdir(tmp_path / "network")) == ["br0.netdev", "eth0.network"]


def test_profiles_apply_mode_without_content_change(tmp_path):
    run_profiles(tmp_path, BATCH)

    result, _unused = run_profiles(tmp_path, BATCH, mode="0640")

    assert result["changed"]
    assert _mode(tmp_path / "network" / "br0.netdev") == 0o640


def test_profiles_do_not_touch_existing_directory_mode(tmp_path):
    directory = tmp_path / "network"
    directory.mkdir()
    directory.chmod(0o750)

    run_profiles(tmp_path, BATCH)

    assert _mode(directory) == 0o750


def test_profiles_check_mode_writes_nothing(tmp_path):
    result, _unused = run_profiles(tmp_path, BATCH, check_mode=True)

    assert result["changed"]
    assert not (tmp_path / "network").exists()


def test_profiles_diff_lists_every_changed_file(tmp_path):
    result, _unused = run_profiles(tmp_path, BATCH, diff=True)

    headers = sorted(d["after_header"] for d in result["diff"])
    assert headers == [
        str(tmp_path / "network" / "br0.netdev"),
        str(tmp_path / "network" / "eth0.network"),
    ]


def test_profiles_purge_removes_only_unmanaged_profile_files(tmp_path):
    directory = tmp_path / "network"
    directory.mkdir()
    (directory / "old.network").write_text("[Match]\n")
    (directory / "README").write_text("keep me\n")
    os.symlink("/dev/null", directory / "99-default.link")  # masks a vendor file

    result, _unused = run_profiles(tmp_path, BATCH, purge=True)

    assert result["purged"] == [str(directory / "old.network")]
    assert sorted(os.listdir(directory)) == [
        "99-default.link",
        "README",
        "br0.netdev",
        "eth0.network",
    ]


# --- validation / rollback ---------------------------------------------------


class FakeValidator:
    """First reload reports an error for ``failing``; the second one is clean."""

    failing = "eth0.network"

    def __init__(self, module, timeout):
        self.reloads = 0

    def can_validate(self):
        return True, None

    def cursor(self):
        return "s=cursor"

    def reload(self):
        self.reloads += 1
        return 0, "", ""

    def collect_journal(self, cursor):
        return [f"Failed to parse {self.failing}"] if self.reloads == 1 else []

    def parse_errors(self, lines):
        if not lines:
            return [], []
        return [dict(message=lines[0], file=self.failing, line=None)], [self.failing]

    def is_failed(self):
        return False


@pytest.fixture
def fake_validator(monkeypatch):
    monkeypatch.setattr(nps, "NetworkdValidator", FakeValidator)
    monkeypatch.setattr(nps.time, "sleep", lambda s: None)


def test_rollback_restores_previous_content_and_mode(tmp_path, fake_validator):
    directory = tmp_path / "network"
    directory.mkdir()
    previous = directory / "eth0.network"
    previous.write_text("# previous\n")
    previous.chmod(0o600)

    result, _unused = run_profiles(tmp_path, BATCH, validate=True)

    assert result["validation"]["rolled_back"] == [str(previous)]
    assert previous.read_text() == "# previous\n"
    assert _mode(previous) == 0o600
    # the unrelated profile stays
    assert (directory / "br0.netdev").exists()


def test_rollback_removes_newly_created_profile(tmp_path, fake_validator):
    result, _unused = run_profiles(tmp_path, BATCH, validate=True)

    assert result["validation"]["ok"]
    assert not (tmp_path / "network" / "eth0.network").exists()
    entry = next(p for p in result["profiles"] if p["name"] == "eth0")
    assert entry["changed"] is False
    assert "rolled back" in entry["msg"]


def test_rollback_restores_purged_file(tmp_path, fake_validator, monkeypatch):
    monkeypatch.setattr(FakeValidator, "failing", "old.network")
    directory = tmp_path / "network"
    directory.mkdir()
    (directory / "old.network").write_text("# old\n")

    result, _unused = run_profiles(tmp_path, BATCH, purge=True, validate=True)

    assert result["validation"]["rolled_back"] == [str(directory / "old.network")]
    assert (directory / "old.network").read_text() == "# old\n"


# ---------------------------------------------------------------------------
# validator
# ---------------------------------------------------------------------------


class CommandModule(FakeModule):
    def __init__(self, outputs):
        super().__init__({})
        self.outputs = outputs
        self.commands = []

    def run_command(self, cmd, check_rc=False):
        self.commands.append(cmd)
        return 0, self.outputs.pop(0) if self.outputs else "", ""


def test_cursor_is_taken_from_the_whole_journal():
    # a unit without journal entries yet would yield no cursor at all
    module = CommandModule(["last message\n-- cursor: s=abc;i=1\n"])

    cursor = NetworkdValidator(module, timeout=5).cursor()

    assert cursor == "s=abc;i=1"
    assert "--unit" not in module.commands[0]
    assert "--show-cursor" in module.commands[0]


def test_journal_after_cursor_is_restricted_to_networkd():
    module = CommandModule(["2026-12-15T10:00:00+0100 host systemd-networkd[1]: hi\n"])

    lines = NetworkdValidator(module, timeout=5).collect_journal("s=abc")

    assert lines == ["2026-12-15T10:00:00+0100 host systemd-networkd[1]: hi"]
    cmd = module.commands[0]
    assert cmd[cmd.index("--unit") + 1] == "systemd-networkd.service"
    assert cmd[cmd.index("--after-cursor") + 1] == "s=abc"


def test_parse_errors_extracts_file_and_line():
    lines = [
        "2026-12-15T10:00:00+0100 host systemd-networkd[1]: "
        "/etc/systemd/network/eth0.network:7: Unknown key 'Foo' in section [Network]",
        "2026-12-15T10:00:01+0100 host systemd-networkd[1]: eth0: Link UP",
    ]

    errors, basenames = NetworkdValidator(CommandModule([]), timeout=5).parse_errors(lines)

    assert basenames == ["eth0.network"]
    assert errors == [
        dict(
            message="/etc/systemd/network/eth0.network:7: Unknown key 'Foo' in section [Network]",
            file="eth0.network",
            line=7,
        )
    ]


# --- validation promises -------------------------------------------------------


class ScriptedValidator:
    """
    Validator whose reload outcomes are scripted per call.

    ``outcomes`` is a list of (rc, journal_lines, failing_basenames, unit_failed)
    tuples, one per reload. Unlike FakeValidator it never succeeds by default:
    a missing outcome fails the test instead of reporting a clean reload.
    """

    outcomes = []
    can_run = (True, None)
    created = 0

    def __init__(self, module, timeout):
        ScriptedValidator.created += 1
        self.reloads = 0
        self._current = None

    def can_validate(self):
        return self.can_run

    def cursor(self):
        return "s=cursor"

    def reload(self):
        assert self.reloads < len(self.outcomes), "unexpected extra networkctl reload"
        self._current = self.outcomes[self.reloads]
        self.reloads += 1
        return self._current[0], "", ""

    def collect_journal(self, cursor):
        return list(self._current[1])

    def parse_errors(self, lines):
        errors = [dict(message=line, file=None, line=None) for line in lines]
        return errors, list(self._current[2])

    def is_failed(self):
        return self._current[3]


@pytest.fixture
def scripted(monkeypatch):
    ScriptedValidator.outcomes = []
    ScriptedValidator.can_run = (True, None)
    ScriptedValidator.created = 0
    monkeypatch.setattr(nps, "NetworkdValidator", ScriptedValidator)
    monkeypatch.setattr(nps.time, "sleep", lambda s: None)
    return ScriptedValidator


def test_failure_after_rollback_fails_the_task(tmp_path, scripted):
    # networkd still broken after the rollback: the task must fail - reporting
    # success here would leave a host without working network config "green"
    scripted.outcomes = [
        (1, ["Failed to parse eth0.network"], ["eth0.network"], False),
        (1, ["Failed to parse other.network"], [], True),
    ]

    with pytest.raises(SystemExit):
        run_profiles(tmp_path, BATCH, validate=True)


def test_failure_after_rollback_reports_what_was_rolled_back(tmp_path, scripted):
    scripted.outcomes = [
        (1, ["Failed to parse eth0.network"], ["eth0.network"], False),
        (1, ["still broken"], [], True),
    ]
    module = FakeModule(
        dict(
            profiles=BATCH,
            directory=str(tmp_path / "network"),
            mode="0644",
            purge=False,
            validate=True,
            validate_strict=False,
            validate_timeout=30,
        )
    )

    with pytest.raises(SystemExit):
        nps.NetworkdProfiles(module).run()

    validation = module.fail_args["validation"]
    assert validation["ok"] is False
    assert validation["rolled_back"] == [str(tmp_path / "network" / "eth0.network")]


def test_unattributable_failure_rolls_back_every_touched_profile(tmp_path, scripted):
    # reload failed but no file is named: everything written in this run is
    # rolled back (the safe choice - the cause cannot be narrowed down)
    scripted.outcomes = [(1, ["networkd: something went wrong"], [], False), (0, [], [], False)]

    result, _module = run_profiles(tmp_path, BATCH, validate=True)

    assert sorted(result["validation"]["rolled_back"]) == [
        str(tmp_path / "network" / "br0.netdev"),
        str(tmp_path / "network" / "eth0.network"),
    ]
    assert not (tmp_path / "network" / "br0.netdev").exists()


def test_validate_has_no_effect_in_check_mode(tmp_path, scripted):
    result, _module = run_profiles(tmp_path, BATCH, check_mode=True, validate=True)

    assert scripted.created == 0
    assert "validation" not in result


def test_validation_is_skipped_with_a_warning_when_impossible(tmp_path, scripted):
    scripted.can_run = (False, "systemd-networkd.service is 'inactive'")

    result, module = run_profiles(tmp_path, BATCH, validate=True)

    assert result["validation"]["skipped"] is True
    assert "inactive" in result["validation"]["skip_reason"]
    assert module.warnings and "validate_strict" in module.warnings[0]
    assert (tmp_path / "network" / "eth0.network").exists()


def test_validate_strict_fails_when_validation_is_impossible(tmp_path, scripted):
    scripted.can_run = (False, "D-Bus system bus socket is not present")

    with pytest.raises(SystemExit) as exc:
        run_profiles(tmp_path, BATCH, validate=True, validate_strict=True)

    assert "D-Bus" in str(exc.value)


def test_purge_in_check_mode_reports_but_keeps_files(tmp_path):
    directory = tmp_path / "network"
    directory.mkdir()
    (directory / "old.network").write_text("[Match]\n")

    result, _module = run_profiles(tmp_path, BATCH, purge=True, check_mode=True)

    assert result["purged"] == [str(directory / "old.network")]
    assert result["changed"]
    assert (directory / "old.network").read_text() == "[Match]\n"
