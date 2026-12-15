# Ansible Role:  `bodsch.systemd.homed`

Configure systemd homed.


## Role Variables

```yaml
systemd_homed: {}
  # default_storage: ""
  # default_filesystem_type: ""     # btrfs

systemd_homed_system_service: {}
  # service: systemd-homed
  # enabled: true
  # state: started
```

### Service

`systemd_homed_system_service` controls the `systemd-homed` service. Keys
that are not set keep their defaults (`service: systemd-homed`,
`enabled: true`). Without an explicit `state`, the state follows `enabled`:
`started` when enabled, `stopped` when disabled.

Disable the service where it is not needed:

```yaml
systemd_homed_system_service:
  enabled: false
```

Debian and Ubuntu ship `systemd-homed` as a separate package, which this role
does not install. If the unit is not installed, only `/etc/systemd/homed.conf`
is written and the service settings are skipped.

A changed configuration restarts the service, unless it is meant to be stopped.

## freedesktop

[systemd homed](https://www.freedesktop.org/software/systemd/man/latest/homed.conf.html)

---

## Author

- Bodo Schulz
