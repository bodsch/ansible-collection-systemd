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


def test_resolved_is_enabled_and_running(host):
    """Without service settings the role keeps systemd-resolved enabled and running."""
    if host.run("systemctl cat systemd-resolved.service").rc != 0:
        pytest.skip("systemd-resolved is not installed on this platform")

    service = host.service("systemd-resolved")
    assert service.is_enabled
    assert service.is_running
