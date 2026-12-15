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
        "/etc/systemd/homed.conf",
    ],
)
def test_systemd_files(host, files):
    d = host.file(files)
    assert d.is_file


def test_homed_is_disabled_and_stopped(host):
    """
    group_vars only set ``enabled: false``. The role has to derive
    ``state: stopped`` from it - otherwise the service keeps running although
    it was switched off, and starts again at the next boot via D-Bus activation.
    """
    if host.run("systemctl cat systemd-homed.service").rc != 0:
        pytest.skip("systemd-homed is not installed on this platform")

    service = host.service("systemd-homed")
    assert not service.is_enabled
    assert not service.is_running
