# -*- coding: utf-8 -*-
# Unit tests for the journalctl module. journalctl itself is not executed.

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import json

import pytest

import ansible_collections.bodsch.systemd.plugins.modules.journalctl as jc


class FakeModule:
    def __init__(self, stdout="", rc=0, **params):
        self.params = dict(
            unit=None,
            units=None,
            identifier=None,
            identifiers=None,
            lines=None,
            reverse=False,
            since=None,
            until=None,
            priority=None,
            grep=None,
            boot=None,
            output=None,
            cursor=None,
            after_cursor=None,
            no_pager=True,
            arguments=[],
        )
        self.params.update(params)
        self.stdout = stdout
        self.rc = rc
        self.commands = []
        self.fail_args = None

    def get_bin_path(self, name, required=False):
        return f"/usr/bin/{name}"

    def run_command(self, args, check_rc=False):
        self.commands.append(args)
        return self.rc, self.stdout, ""

    def log(self, *args, **kwargs):
        pass

    def fail_json(self, **kwargs):
        self.fail_args = kwargs
        raise SystemExit(kwargs.get("msg"))


def _entries(n):
    return [{"__CURSOR": f"s=c{i}", "MESSAGE": f"message {i} {{with braces}}"} for i in range(n)]


def run(stdout="", **params):
    module = FakeModule(stdout=stdout, **params)
    return jc.JournalCtl(module).run(), module


# ---------------------------------------------------------------------------
# JSON parsing
# ---------------------------------------------------------------------------


def test_json_output_is_parsed():
    stdout = "\n".join(json.dumps(e) for e in _entries(3)) + "\n"

    result, _unused = run(stdout, output="json")

    assert [e["__CURSOR"] for e in result["entries"]] == ["s=c0", "s=c1", "s=c2"]


def test_json_pretty_output_is_parsed():
    stdout = "\n".join(json.dumps(e, indent=8) for e in _entries(3)) + "\n"

    result, _unused = run(stdout, output="json-pretty")

    assert [e["__CURSOR"] for e in result["entries"]] == ["s=c0", "s=c1", "s=c2"]
    assert result["entries"][1]["MESSAGE"] == "message 1 {with braces}"


def test_unparsable_lines_are_skipped():
    stdout = "-- No entries --\n" + json.dumps(_entries(1)[0]) + "\n{broken\n"

    result, _unused = run(stdout, output="json")

    assert [e["__CURSOR"] for e in result["entries"]] == ["s=c0"]


def test_no_entries_for_text_output():
    result, _unused = run("Dec 15 host foo[1]: {not json}\n", output="short")

    assert "entries" not in result


# ---------------------------------------------------------------------------
# cursor: always the chronologically newest entry
# ---------------------------------------------------------------------------


def test_cursor_is_last_entry_in_normal_order():
    stdout = "\n".join(json.dumps(e) for e in _entries(3))

    result, _unused = run(stdout, output="json")

    assert result["cursor"] == "s=c2"


@pytest.mark.parametrize(
    "params",
    [
        dict(reverse=True),
        dict(arguments=["-r"]),
        dict(arguments=["--reverse"]),
        dict(arguments=["-qr"]),
    ],
)
def test_cursor_is_first_entry_when_reversed(params):
    # newest first: s=c2, s=c1, s=c0
    stdout = "\n".join(json.dumps(e) for e in reversed(_entries(3)))

    result, _unused = run(stdout, output="json", **params)

    assert result["cursor"] == "s=c2"


def test_no_cursor_without_entries():
    result, _unused = run("", output="json")

    assert result["entries"] == []
    assert "cursor" not in result


# ---------------------------------------------------------------------------
# blocking arguments
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "arguments",
    [
        ["-f"],
        ["--follow"],
        ["-rf"],
        ["-fn", "10"],
        ["--foll"],
        ["--fol"],
    ],
)
def test_follow_is_rejected_in_any_spelling(arguments):
    module = FakeModule(arguments=arguments)

    with pytest.raises(SystemExit):
        jc.JournalCtl(module).run()

    assert "follow" in module.fail_args["msg"]
    assert module.commands == []


@pytest.mark.parametrize(
    "arguments",
    [
        ["-uf"],  # -u with value "f" (a unit named f)
        ["-n5"],
        ["--force"],
        ["--fields"],
        ["-x", "--no-hostname"],
    ],
)
def test_harmless_arguments_are_accepted(arguments):
    _unused, module = run(arguments=arguments)

    assert module.commands[0][-len(arguments):] == arguments


# ---------------------------------------------------------------------------
# command line / errors
# ---------------------------------------------------------------------------


def test_command_line_combines_scalar_and_list_options():
    _unused, module = run(
        unit="a.service",
        units=["b.service", "a.service"],
        identifier="cron",
        lines=10,
        reverse=True,
        priority="err",
        output="json",
    )

    assert module.commands[0] == [
        "/usr/bin/journalctl",
        "--no-pager",
        "--unit", "a.service",
        "--unit", "b.service",
        "--identifier", "cron",
        "--lines", "10",
        "--reverse",
        "--priority", "err",
        "--output", "json",
    ]


def test_non_zero_rc_fails_with_diagnostics():
    module = FakeModule(rc=1, stdout="")

    with pytest.raises(SystemExit):
        jc.JournalCtl(module).run()

    assert module.fail_args["rc"] == 1
    assert "rc=1" in module.fail_args["msg"]
