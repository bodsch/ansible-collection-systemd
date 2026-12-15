# Tests

Tests for the plugins/modules of this collection that do **not** require a
dedicated role or a molecule scenario.

## Layout

```
tests/
├── integration/targets/
│   ├── networkd_profiles/        # networkd_profile + networkd_profiles: rendering / mode / purge / check mode
│   ├── service_info/             # read-only D-Bus queries (needs systemd + python3-dbus, skips itself otherwise)
│   ├── systemd_timer/            # present / idempotency / check mode / absent / validation
│   └── unit_file/                # unit files / drop-ins / ownership / validation
└── unit/plugins/
    ├── test_python_compat.py     # plugins must run on Python 3.10 (Ubuntu 22.04; Debian 12 has 3.11)
    ├── filter/
    │   └── test_filters.py       # valid_list / service / service_settings
    ├── module_utils/
    │   ├── test_systemd.py       # SystemdClient with a faked D-Bus (skipped without python3-dbus)
    │   └── test_unit_files.py    # resolve_scope / ensure_directory / install_file / remove_file
    └── modules/
        ├── test_journalctl.py
        ├── test_module_docs.py   # DOCUMENTATION / EXAMPLES / RETURN of every module are valid YAML
        ├── test_networkd_profiles.py
        ├── test_service_info.py
        ├── test_systemd_timer.py
        └── test_unit_file.py
```

The `unit_file`, `systemd_timer` and `networkd_profiles` integration targets
are hermetic: they render into a temporary directory (no `daemon_reload`, no
`enabled`, no `validate`), so they need neither root, `python3-dbus` nor a
running service manager. `service_info` queries the real system manager
read-only and skips itself when systemd is not running or `python3-dbus` is
missing.

## CI

| Workflow | Runs |
| :---- | :---- |
| `.github/workflows/plugins.yml` | `ansible-test sanity` for `plugins/`, all unit tests (Python 3.10 / ansible-core 2.17, 3.11 / 2.18, 3.12 and 3.13 / latest, with `dbus-python`) and all integration targets (Python 3.12 and 3.13) |
| `.github/workflows/<role>.yml` | molecule scenarios of the respective role |

### Sanity ignores

`tests/sanity/ignore-<ansible-core version>.txt` exempts two
`validate-modules` rules that only apply to collections shipped with the
Ansible community package (`missing-gplv3-license` - this collection is
Apache-2.0 licensed - and `import-before-documentation`). ansible-test only
reads the file for the running ansible-core version: when a new ansible-core
release becomes "latest" in CI, copy the newest file to
`ignore-<new version>.txt`.

## Running with `ansible-test` (official)

`ansible-test` requires the collection to live at a real path ending in
`ansible_collections/<namespace>/<name>/` (symlinks are resolved and do not
count). With the checkout located accordingly:

```sh
cd .../ansible_collections/bodsch/systemd

ansible-test units       --local --python 3.12
ansible-test integration --local --python 3.12 systemd_timer
ansible-test integration --local --python 3.12 unit_file
ansible-test integration --local --python 3.12 networkd_profiles
ansible-test integration --local --python 3.12 service_info
```

The `unit_file` unit and integration tests require the `bodsch.core` collection
declared in `galaxy.yml`.

## Running without that layout (quick, location-independent)

Make the working tree importable under its collection namespace once:

```sh
mkdir -p /tmp/sdtest/ansible_collections/bodsch
ln -sfn "$PWD" /tmp/sdtest/ansible_collections/bodsch/systemd
export ANSIBLE_COLLECTIONS_PATH="/tmp/sdtest:$HOME/.ansible/collections"
```

### Unit tests via pytest

```sh
PYTHONPATH=/tmp/sdtest:$HOME/.ansible/collections python3 -m pytest tests/unit -v
```

### Integration target via a wrapper play

The integration target is a plain tasks file, so it can be driven by any
playbook that imports it:

```sh
cat > /tmp/wrap.yml <<'YML'
---
- hosts: localhost
  gather_facts: false
  tasks:
    - import_tasks: "{{ tasks_file }}"
YML

ansible-playbook -i localhost, -c local /tmp/wrap.yml \
    -e tasks_file="$PWD/tests/integration/targets/systemd_timer/tasks/main.yml"
```
