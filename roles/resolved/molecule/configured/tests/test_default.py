from __future__ import annotations, unicode_literals

import pytest
from helper.molecule import infra_hosts

testinfra_hosts = infra_hosts(host_name="instance")

# --- tests -----------------------------------------------------------------


@pytest.mark.parametrize(
    "directories",
    [
        "/etc/systemd",
    ],
)
def test_directories(host, directories):
    d = host.file(directories)
    assert d.is_directory


@pytest.mark.parametrize(
    "files",
    [
        "/etc/systemd/resolved.conf",
    ],
)
def test_systemd_files(host, files):
    d = host.file(files)
    assert d.is_file


def test_resolved_is_disabled_and_stopped(host):
    """
    group_vars only set ``enabled: false`` - the case of a host that runs its
    own resolver. The role has to derive ``state: stopped`` from it; a resolved
    that keeps running holds 127.0.0.53:53 and answers next to the own
    resolver, and starts again at the next boot if it stays enabled.
    """
    if host.run("systemctl cat systemd-resolved.service").rc != 0:
        pytest.skip("systemd-resolved is not installed on this platform")

    service = host.service("systemd-resolved")
    assert not service.is_enabled
    assert not service.is_running
