#!/usr/bin/python

# (c) 2020-2023, Bodo Schulz <bodo@boone-schulz.de>
# Apache-2.0 (see LICENSE or https://opensource.org/license/apache-2-0)
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import os
from typing import Any

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.bodsch.core.plugins.module_utils.module_results import results
from ansible_collections.bodsch.systemd.plugins.module_utils.unit_files import (
    install_file,
    remove_file,
    resolve_scope,
)

# ---------------------------------------------------------------------------------------

DOCUMENTATION = """
module: unit_file
author:
  - Bodo 'bodsch' Schulz (@bodsch)
short_description: Creates a systemd unit file.
version_added: 1.2.0

description:
  - Creates, updates or removes a systemd unit file and its drop-ins.
  - The C(service), C(timer) and C(socket) types are supported.

options:
  scope:
    description:
      - Defines whether a system-wide or a per-user unit is managed.
      - C(user) writes the unit into the C(.config/systemd/user) directory of the
        user given in I(user), owned by that user.
    type: str
    choices: [ system, user ]
    default: system
  user:
    description:
      - Target user when I(scope=user).
      - Required when I(scope=user), ignored when I(scope=system).
    type: str
  path:
    description:
      - Base directory for the unit file.
      - Defaults to C(/lib/systemd/system) for I(scope=system) and to
        C(~<user>/.config/systemd/user) for I(scope=user).
      - When set explicitly, it overrides the scope-based default for units
        and drop-ins.
    type: str
  owner:
    description:
      - Owner of the unit and drop-in files.
      - Defaults to C(root) for I(scope=system) and to I(user) for I(scope=user).
    type: str
  group:
    description:
      - Group of the unit and drop-in files.
      - Defaults to C(root) for I(scope=system) and to the primary group of I(user)
        for I(scope=user).
    type: str
  unit_type:
    description:
      - The unit type to be created.
    type: str
    choices: [ service, timer, socket ]
    default: service
  name:
    description:
      - The name of the unit file (without the unit type suffix).
    type: str
    required: true
  state:
    description:
      - Whether to install (C(present)) or remove (C(absent)) the unit file.
      - With C(absent), only drop-ins marked with C(state=absent) are removed.
    type: str
    choices: [ absent, present ]
    default: present
  overwrite:
    description:
      - Whether an existing unit file or drop-in may be replaced.
      - If C(false), files that already exist are left untouched (content and ownership);
        missing files are still created.
    type: bool
    default: true
  drop_ins:
    description:
      - A list of systemd drop-ins, written to C(<name>.<unit_type>.d/<drop-in name>.conf).
      - Each entry needs a C(name) and may carry C(state) (C(present)/C(absent));
        the other keys follow the structure of a normal unit file.
    type: list
    elements: dict
    default: []
  unit_file:
    description:
      - The content of the unit file; keys are section names (C(Unit),
        C(Service), ...), values the options of that section.
    type: dict
    default: {}

"""

EXAMPLES = """
- name: create getty drop-ins
  bodsch.systemd.unit_file:
    name: "getty@tty1"
    state: "present"
    unit_type: "service"
    drop_ins:
      - name: autologin
        state: present
        service:
          ExecStart:
            - ""
            - "{% raw %}-/sbin/agetty -o '-p -f -- \\\\u' --noclear --autologin username %I $TERM{% endraw %}"
          Type: simple

      - name: noclear
        state: absent
        service:
          TTYVTDisallocate: false
  when:
    - ansible_service_mgr == 'systemd'

- name: create systemd unit file
  bodsch.systemd.unit_file:
    name: "vaultwarden"
    state: "present"
    unit_type: "service"
    unit_file:
      description: |
        #
        #
        #
        #
        #
        #

      Unit:
        Description: Vaultwarden API server
        Documentation: https://github.com/dani-garcia/vaultwarden
        After: network.target
      Service:
        Type: simple
        User: vaultwarden
        Group: vaultwarden
        LimitNOFILE: 1048576
        UMask: "0077"

        ExecStart: /usr/bin/vaultwarden
        EnvironmentFile: /etc/vaultwarden/config.env
      Install:
        WantedBy: multi-user.target
  when:
    - ansible_service_mgr == 'systemd'

- name: create systemd socket
  bodsch.systemd.unit_file:
    name: "systemd-initctl"
    state: "present"
    unit_type: "socket"
    unit_file:
      description: |
        #  SPDX-License-Identifier: LGPL-2.1-or-later
        #
        #  This file is part of systemd.
        #
        #  systemd is free software; you can redistribute it and/or modify it
        #  under the terms of the GNU Lesser General Public License as published by
        #  the Free Software Foundation; either version 2.1 of the License, or
        #  (at your option) any later version.
      unit:
        Description: initctl Compatibility Named Pipe
        Documentation: man:systemd-initctl.socket(8)
        DefaultDependencies: no
        Before: sockets.target

      Socket:
        ListenFIFO: /run/initctl
        Symlinks: /dev/initctl
        SocketMode: "0600"
  when:
    - ansible_service_mgr == 'systemd'


- name: create systemd timer
  bodsch.systemd.unit_file:
    name: "systemd-tmpfiles-clean"
    state: "present"
    unit_type: "timer"
    unit_file:
      unit:
        Description: Daily Cleanup of Temporary Directories
        Documentation: man:tmpfiles.d(5) man:systemd-tmpfiles(8)
        ConditionPathExists: "!/etc/initrd-release"
      timer:
        OnBootSec: 15min
        OnUnitActiveSec: 1d
  when:
    - ansible_service_mgr == 'systemd'

- name: create a per-user systemd unit
  bodsch.systemd.unit_file:
    name: "backup"
    scope: user
    user: alice
    unit_type: service
    unit_file:
      Unit:
        Description: User backup service
      Service:
        Type: oneshot
        ExecStart: /usr/local/bin/backup
"""

RETURN = """
changed:
  description: Whether a unit file or drop-in was created, changed or removed.
  type: bool
  returned: always
msg:
  description: Readable edition of what has been done.
  type: str
  returned: when at least one file was processed
"""

# --------------------------------------------------------------------------------------------------

UNIT_TPL = """# generated by ansible

{% if item.description is defined %}
{{ item.description }}
{% set _ = item.pop('description') %}
{% endif %}
{% for section, options in item.items() %}
[{{ section | capitalize }}]
  {% for option, values in options.items() %}
    {% if values is string or values is number %}
{{ option.ljust(34) }} = {{ values }}
    {% else %}
      {% for value in values %}
{{ option.ljust(34) }} = {{ value }}
      {% endfor %}
    {% endif %}
  {% endfor %}

{% endfor %}
{#
#}
"""


class SystemdUnitFile:
    """
    Manage a systemd unit file and its drop-ins for system or user scope.

    The unit file is written to ``<base_path>/<name>.<unit_type>``, drop-ins
    to ``<drop_in_base_path>/<name>.<unit_type>.d/<drop-in>.conf``. Content is
    rendered from ``UNIT_TPL`` in memory and only written if it differs from
    the existing file, so repeated runs are idempotent. Writing, ownership and
    removal are delegated to ``module_utils.unit_files`` (shared with
    ``systemd_timer``).

    Attributes:
        module: The active AnsibleModule instance.
        overwrite: Whether existing files may be replaced. Defaults to ``True``
            and is also defined on class level so instances created without
            ``__init__`` (e.g. in unit tests) behave like the module default.
    """

    module = None
    overwrite: bool = True

    def __init__(self, module: AnsibleModule) -> None:
        """
        Read the module parameters and resolve paths and ownership.

        For ``scope=system`` drop-ins go to ``/etc/systemd/system`` unless an
        explicit ``path`` is given; for ``scope=user`` (or an explicit ``path``)
        unit file and drop-ins share the same base directory.

        Args:
            module: The active AnsibleModule instance.

        Raises:
            SystemExit: Via ``module.fail_json()`` if ``scope=user`` refers to
                an unknown user.
        """
        self.module: AnsibleModule = module

        self.module.log("SystemdUnitFile::__init__()")

        self.unit_type = module.params.get("unit_type")
        self.name = module.params.get("name")
        self.state = module.params.get("state")
        self.overwrite = bool(module.params.get("overwrite", True))
        self.drop_ins = module.params.get("drop_ins")
        self.unit_file = module.params.get("unit_file")
        self.scope = module.params.get("scope")
        self.user = module.params.get("user")

        self.base_path, self.owner, self.group = resolve_scope(
            module,
            scope=self.scope,
            user=self.user,
            path=module.params.get("path"),
            owner=module.params.get("owner"),
            group=module.params.get("group"),
        )

        self.drop_in_base_path = (
            self.base_path
            if self.scope == "user" or module.params.get("path")
            else "/etc/systemd/system"
        )

    @property
    def unit_file_path(self) -> str:
        """Path of the main unit file: ``<base_path>/<name>.<unit_type>``."""
        return os.path.join(self.base_path, f"{self.name}.{self.unit_type}")

    @property
    def drop_in_directory(self) -> str:
        """Drop-in directory: ``<drop_in_base_path>/<name>.<unit_type>.d``."""
        return os.path.join(self.drop_in_base_path, f"{self.name}.{self.unit_type}.d")

    def run(self) -> dict[str, Any]:
        """
        Execute the module according to ``state``.

        Returns:
            The module result with ``changed``, ``failed`` and, if available,
            ``msg``.
        """
        self.module.log("SystemdUnitFile::run()")

        if self.state == "absent":
            return self.clean_unit_files()

        return self.create_unit_files()

    def create_unit_files(self) -> dict[str, Any]:
        """
        Write the configured drop-ins and the unit file (``state=present``).

        Drop-ins with ``state=absent`` inside ``drop_ins`` are removed.

        Returns:
            The aggregated module result, see ``_summarize()``.
        """
        self.module.log("SystemdUnitFile::create_unit_files()")

        result_state: list[dict[str, dict[str, Any]]] = []

        if isinstance(self.drop_ins, list) and len(self.drop_ins) > 0:
            result_state.extend(self.create_drop_in(self.drop_ins))

        if isinstance(self.unit_file, dict) and len(self.unit_file) > 0:
            result_state.append(
                {self.unit_file_path: self.create_unit_file(self.unit_file)}
            )

        return self._summarize(result_state)

    def clean_unit_files(self) -> dict[str, Any]:
        """
        Remove files for ``state=absent``.

        Only drop-ins that are explicitly marked with ``state: absent`` are
        removed. The unit file is removed if ``unit_file`` is non-empty.

        Returns:
            The aggregated module result, see ``_summarize()``.
        """
        self.module.log("SystemdUnitFile::clean_unit_files()")

        result_state: list[dict[str, dict[str, Any]]] = []

        if isinstance(self.drop_ins, list):
            for drop_in in self.drop_ins:
                if drop_in.get("state", "present") == "absent":
                    path = os.path.join(
                        self.drop_in_directory, f"{drop_in.get('name')}.conf"
                    )
                    result_state.append({path: self.__remove_unit(path)})

        if isinstance(self.unit_file, dict) and len(self.unit_file) > 0:
            path = self.unit_file_path
            result_state.append({path: self.__remove_unit(path)})

        return self._summarize(result_state)

    def create_drop_in(
        self, data: list[dict[str, Any]]
    ) -> list[dict[str, dict[str, Any]]]:
        """
        Write or remove the given drop-ins.

        The drop-in directory is created (with the target ownership) when the
        first drop-in is written.

        Args:
            data: List of drop-in definitions. Each entry needs a ``name`` and
                may carry ``state`` (``present``/``absent``, default
                ``present``); all other keys are rendered as unit sections.

        Returns:
            One ``{path: result}`` entry per drop-in, suitable as input for
            ``bodsch.core`` ``results()``.
        """
        self.module.log(f"SystemdUnitFile::create_drop_in(data: {data})")

        result_state: list[dict[str, dict[str, Any]]] = []

        for drop_in in data:
            path = os.path.join(self.drop_in_directory, f"{drop_in.get('name')}.conf")

            if drop_in.get("state", "present") == "present":
                content = self.__template(drop_in)
                result_state.append({path: self.__install(content, path)})
            else:
                result_state.append({path: self.__remove_unit(path)})

        return result_state

    def create_unit_file(self, data: dict[str, Any]) -> dict[str, Any]:
        """
        Render and install the main unit file.

        Args:
            data: Unit definition; keys are section names (``Unit``,
                ``Service``, ...), values the options of that section.

        Returns:
            The result of ``__install()``, or an unchanged result if
            ``state`` is not ``present``.
        """
        self.module.log(f"SystemdUnitFile::create_unit_file(data: {data})")

        if self.state != "present":
            return dict(changed=False, failed=False)

        content = self.__template(data)

        return self.__install(content, self.unit_file_path)

    def __install(self, content: str, path: str) -> dict[str, Any]:
        """
        Install one file via ``install_file()`` and describe the outcome.

        Args:
            content: Rendered file content.
            path: Destination path.

        Returns:
            A result with ``changed`` and ``msg``.
        """
        self.module.log(f"SystemdUnitFile::__install(path: {path})")

        res = install_file(
            self.module,
            path,
            content,
            owner=self.owner,
            group=self.group,
            overwrite=self.overwrite,
        )

        if res["skipped"]:
            msg = "The unit-file already exists and 'overwrite' is disabled."
        elif res["created"]:
            msg = "The unit-file was successfully created"
        elif res["changed"]:
            msg = "The unit-file was successfully changed"
        else:
            msg = "The unit-file has not been changed"

        return dict(changed=res["changed"], msg=msg)

    def __remove_unit(self, path: str) -> dict[str, Any]:
        """
        Remove a unit file or drop-in if it exists.

        Args:
            path: Path of the file to remove.

        Returns:
            A result with ``changed`` (``True`` if the file was removed),
            ``failed`` and ``msg``.
        """
        self.module.log(f"SystemdUnitFile::__remove_unit(path: {path})")

        if remove_file(self.module, path):
            return dict(
                changed=True,
                failed=False,
                msg="The unit-file was successfully removed.",
            )

        return dict(
            changed=False,
            failed=False,
            msg="The unit-file has already been removed.",
        )

    def _summarize(
        self, result_state: list[dict[str, dict[str, Any]]]
    ) -> dict[str, Any]:
        """
        Reduce per-file results to the documented module result.

        The aggregation itself is done by ``bodsch.core`` ``results()``; this
        method only maps its output onto ``changed``, ``failed`` and ``msg``.

        Args:
            result_state: Per-file results as ``[{path: result}, ...]``.

        Returns:
            ``changed`` is ``True`` if any file changed, ``failed`` if any
            file failed. ``msg`` is taken from the first changed file,
            otherwise from the last processed one, and omitted if neither
            provides one.
        """
        _has_state, has_changed, has_failed, _state, changed, _failed = results(
            self.module, result_state
        )

        result: dict[str, Any] = dict(changed=has_changed, failed=has_failed)

        if changed:
            source = next(iter(changed.values()))
        elif result_state:
            source = next(iter(result_state[-1].values()))
        else:
            source = {}

        if source.get("msg"):
            result["msg"] = source["msg"]

        return result

    def __template(self, data: dict[str, Any]) -> str | None:
        """
        Render a unit file or drop-in from ``UNIT_TPL``.

        The keys ``name`` and ``state`` are control fields and not rendered.
        The input is not modified, since it is part of ``module.params``.

        Args:
            data: Section definitions, optionally including ``name``/``state``.

        Returns:
            The rendered file content, or ``None`` if ``data`` is not a dict.
        """
        if not isinstance(data, dict):
            return None

        from jinja2 import Template

        # work on a copy: the caller's dict is module.params and must stay intact
        data = {k: v for k, v in data.items() if k not in ("name", "state")}

        tm = Template(UNIT_TPL, trim_blocks=True, lstrip_blocks=True)

        return tm.render(item=data)


def main() -> None:
    """Module entry point: build the argument spec and run SystemdUnitFile."""
    args = dict(
        unit_type=dict(
            choices=["service", "socket", "timer"], default="service", type="str"
        ),
        name=dict(required=True, type="str"),
        state=dict(
            choices=[
                "absent",
                "present",
            ],
            default="present",
            type="str",
        ),
        overwrite=dict(required=False, default=True, type="bool"),
        drop_ins=dict(required=False, default=[], type="list", elements="dict"),
        unit_file=dict(required=False, default={}, type="dict"),
        scope=dict(type="str", default="system", choices=["system", "user"]),
        user=dict(type="str", required=False, default=None),
        path=dict(type="str", default=None),
        owner=dict(type="str", default=None),
        group=dict(type="str", default=None),
    )

    module = AnsibleModule(
        argument_spec=args,
        supports_check_mode=False,
        required_if=[
            ("scope", "user", ("user",)),
        ],
    )

    k = SystemdUnitFile(module)
    result = k.run()

    # module.log(msg=f"= result: {result}")

    module.exit_json(**result)


# import module snippets
if __name__ == "__main__":
    main()
