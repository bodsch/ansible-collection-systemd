#!/usr/bin/python3
# -*- coding: utf-8 -*-

# (c) 2020-2023, Bodo Schulz <bodo@boone-schulz.de>
# Apache-2.0 (see LICENSE or https://opensource.org/license/apache-2-0)
# SPDX-License-Identifier: Apache-2.0

from __future__ import annotations

import grp
import os
import pwd
import shutil
import tempfile
from typing import Any, Dict, List, Optional, Tuple

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.bodsch.core.plugins.module_utils.atomic_file import (
    AtomicFileWriter,
)
from ansible_collections.bodsch.core.plugins.module_utils.checksum import Checksum
from ansible_collections.bodsch.core.plugins.module_utils.module_results import results

# ---------------------------------------------------------------------------------------

DOCUMENTATION = """
module: unit_file
author:
  - Bodo 'bodsch' Schulz (@bodsch)
short_description: Creates a systemd unit file.
version_added: 1.2.0

description:
  - Creates a systemd unit file.
  - The `service`, `timer` and `socket` types are supported.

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
      - The (C(service), C(timer) and C(socket)) types are supported.
      - Default is C(service).
    type: str
    choices: [ service, timer, socket ]
  name:
    description:
      - The name of the unit file.
    type: str
  state:
    description:
      - Whether to install (C(present) or remove (C(absent) a unit file.
      - Default is C(present).
    type: str
    choices: [ absent, present ]
  overwrite:
    description:
      - Whether an existing unit file or drop-in may be replaced.
      - If C(false), files that already exist are left untouched (content and ownership);
        missing files are still created.
    type: bool
    default: true
  drop_ins:
    description:
      - A list of possible systemd drop-ins.
      - The structure corresponds exactly to that of a normal unit file.
    type: list
  unit_file:
    description: The content of a systemd unit file.
    type: dict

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
  type: bool
  description: Status of the action
msg:
  type: str
  description: Readable edition of what has been done.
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
    rendered from ``UNIT_TPL`` into a private temporary directory first and only
    moved into place if its checksum differs from the existing file, so repeated
    runs are idempotent.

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

        self.base_path, self.owner, self.group = self._resolve_scope(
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

        self.tmp_directory = None

    def run(self) -> Dict[str, Any]:
        """
        Execute the module according to ``state``.

        The temporary render directory is always removed, also on errors.

        Returns:
            The module result with ``changed``, ``failed`` and, if available,
            ``msg``.
        """
        self.module.log("SystemdUnitFile::run()")

        result = dict(
            failed=False,
            changed=False,
        )

        try:
            self.checksum = Checksum(self.module)

            if self.state == "absent":
                result = self.clean_unit_files()
            else:
                result = self.create_unit_files()

            return result
        finally:
            if self.tmp_directory and os.path.exists(self.tmp_directory):
                shutil.rmtree(self.tmp_directory)

    def create_unit_files(self) -> Dict[str, Any]:
        """
        Write the configured drop-ins and the unit file (``state=present``).

        Drop-ins with ``state=absent`` inside ``drop_ins`` are removed.

        Returns:
            The aggregated module result, see ``_summarize()``.
        """
        self.module.log("SystemdUnitFile::create_unit_files()")

        result_state: List[Dict[str, Dict[str, Any]]] = []

        has_drop_ins = isinstance(self.drop_ins, list) and len(self.drop_ins) > 0
        has_unit_file = isinstance(self.unit_file, dict) and len(self.unit_file) > 0

        if has_drop_ins or has_unit_file:
            self.tmp_directory = tempfile.mkdtemp(prefix="systemd_unit.")

        if has_drop_ins:
            result_state.extend(self.create_drop_in(self.drop_ins))

        if has_unit_file:
            result_state.append(
                {self.unit_file_path: self.create_unit_file(self.unit_file)}
            )

        return self._summarize(result_state)

    def clean_unit_files(self) -> Dict[str, Any]:
        """
        Remove files for ``state=absent``.

        Only drop-ins that are explicitly marked with ``state: absent`` are
        removed. The unit file is removed if ``unit_file`` is non-empty.

        Returns:
            The aggregated module result, see ``_summarize()``.
        """
        self.module.log("SystemdUnitFile::clean_unit_files()")

        result_state: List[Dict[str, Dict[str, Any]]] = []

        if isinstance(self.drop_ins, list) and len(self.drop_ins) > 0:

            service_name = os.path.join(
                self.drop_in_base_path, f"{self.name}.{self.unit_type}.d"
            )

            for drop_in in self.drop_ins:
                name = drop_in.get("name")
                state = drop_in.get("state", "present")

                if state == "absent":
                    unit_file = os.path.join(service_name, f"{name}.conf")
                    result_state.append({unit_file: self.__remove_unit(unit_file)})

        if isinstance(self.unit_file, dict) and len(self.unit_file) > 0:
            unit_file = self.unit_file_path
            result_state.append({unit_file: self.__remove_unit(unit_file)})

        return self._summarize(result_state)

    def create_drop_in(
        self, data: List[Dict[str, Any]]
    ) -> List[Dict[str, Dict[str, Any]]]:
        """
        Write or remove the given drop-ins.

        The ``<name>.<unit_type>.d`` directory is created with the target
        ownership if it does not exist yet.

        Args:
            data: List of drop-in definitions. Each entry needs a ``name`` and
                may carry ``state`` (``present``/``absent``, default
                ``present``); all other keys are rendered as unit sections.

        Returns:
            One ``{path: result}`` entry per drop-in, suitable as input for
            ``bodsch.core`` ``results()``.
        """
        self.module.log(f"SystemdUnitFile::create_drop_in(data: {data})")

        service_name = os.path.join(
            self.drop_in_base_path, f"{self.name}.{self.unit_type}.d"
        )

        if not os.path.exists(service_name):
            self._ensure_directory(service_name)

        result_state: List[Dict[str, Dict[str, Any]]] = []

        for drop_in in data:
            name = drop_in.get("name")
            state = drop_in.get("state", "present")

            unit_file = os.path.join(service_name, f"{name}.conf")

            if state == "present":
                file_temporary = os.path.join(self.tmp_directory, f"{name}.conf")

                content = self.__template(drop_in)

                with open(file_temporary, "w", encoding="utf-8") as fh:
                    fh.write(content)

                result_state.append({unit_file: self.__changed(file_temporary, unit_file)})

            else:
                result_state.append({unit_file: self.__remove_unit(unit_file)})

        return result_state

    def create_unit_file(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Render and install the main unit file.

        Args:
            data: Unit definition; keys are section names (``Unit``,
                ``Service``, ...), values the options of that section.

        Returns:
            The result of ``__changed()``, or an unchanged result if
            ``state`` is not ``present``.
        """
        self.module.log(f"SystemdUnitFile::create_unit_file(data: {data})")

        unit_file = self.unit_file_path
        file_temporary = os.path.join(
            self.tmp_directory, f"{self.name}.{self.unit_type}"
        )

        if self.state == "present":
            data = self.__template(data)

            with AtomicFileWriter(destination=file_temporary, mode="w", encoding="utf-8") as fh:
                fh.write(data)

            result = self.__changed(file_temporary, unit_file)
        else:
            result = dict(changed=False, failed=False)

        return result

    def __changed(self, file_temporary: str, unit_file: str) -> Dict[str, Any]:
        """
        Install a rendered file if its content differs and reconcile ownership.

        If the destination exists and ``overwrite`` is disabled, it is left
        untouched (content and ownership) and the result is unchanged.
        Otherwise the rendered file replaces the destination when the checksums
        differ, and owner and group are applied in either case.

        Args:
            file_temporary: Path of the freshly rendered file.
            unit_file: Destination path.

        Returns:
            A result with ``changed`` and ``msg``.
        """
        self.module.log(f"SystemdUnitFile::__changed(file_temporary: {file_temporary}, unit_file: {unit_file})")

        old_checksum = self.checksum.checksum_from_file(unit_file)

        if old_checksum is not None and not self.overwrite:
            return dict(
                changed=False,
                msg="The unit-file already exists and 'overwrite' is disabled.",
            )

        new_checksum = self.checksum.checksum_from_file(file_temporary)

        changed = not (new_checksum == old_checksum)
        new_file = False
        msg = "The unit-file has not been changed"

        # self.module.log(msg=f"   file_name      {unit_file}")
        # self.module.log(msg=f"   file_temporary {file_temporary}")
        # self.module.log(msg=f"   old_checksum   {old_checksum}")
        # self.module.log(msg=f"   new_checksum   {new_checksum}")
        # self.module.log(msg=f"   changed        {changed}")

        if changed:
            new_file = old_checksum is None
            self._ensure_directory(os.path.dirname(unit_file))
            shutil.move(file_temporary, unit_file)

        owner_changed = self.module.set_owner_if_different(unit_file, self.owner, False)
        group_changed = self.module.set_group_if_different(unit_file, self.group, False)
        changed = bool(changed or owner_changed or group_changed)
        if changed:
            msg = "The unit-file was successfully changed"

        if new_file:
            msg = "The unit-file was successfully created"

        result = dict(changed=changed, msg=msg)

        return result

    def __remove_unit(self, unit_file: str) -> Dict[str, Any]:
        """
        Remove a unit file or drop-in if it exists.

        Args:
            unit_file: Path of the file to remove.

        Returns:
            A result with ``changed`` (``True`` if the file was removed),
            ``failed`` and ``msg``.
        """
        self.module.log(f"SystemdUnitFile::__remove_unit(unit_file: {unit_file})")

        if os.path.exists(unit_file):
            os.remove(unit_file)

            result = dict(
                changed=True,
                failed=False,
                msg="The unit-file was successfully removed.",
            )
        else:
            result = dict(
                changed=False,
                failed=False,
                msg="The unit-file has already been removed.",
            )

        return result

    @property
    def unit_file_path(self) -> str:
        """Path of the main unit file: ``<base_path>/<name>.<unit_type>``."""
        return os.path.join(self.base_path, f"{self.name}.{self.unit_type}")

    def _summarize(
        self, result_state: List[Dict[str, Dict[str, Any]]]
    ) -> Dict[str, Any]:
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
        _, has_changed, has_failed, _, changed, _ = results(self.module, result_state)

        result: Dict[str, Any] = dict(changed=has_changed, failed=has_failed)

        if changed:
            source = next(iter(changed.values()))
        elif result_state:
            source = next(iter(result_state[-1].values()))
        else:
            source = {}

        if source.get("msg"):
            result["msg"] = source["msg"]

        return result

    def _ensure_directory(self, directory: str) -> None:
        """
        Create a directory including missing parents with the target ownership.

        Unlike ``os.makedirs()`` alone, every directory that is newly created
        gets ``owner``, ``group`` and mode ``0755``. Existing directories are
        not modified.

        Args:
            directory: The directory that must exist afterwards.
        """
        self.module.log(f"SystemdUnitFile::_ensure_directory(directory: {directory})")

        to_create = []
        current = directory

        while current and not os.path.isdir(current):
            to_create.append(current)
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent

        for new_dir in reversed(to_create):
            os.makedirs(new_dir, exist_ok=True)
            self.module.set_owner_if_different(new_dir, self.owner, False)
            self.module.set_group_if_different(new_dir, self.group, False)
            self.module.set_mode_if_different(new_dir, "0755", False)

    def __template(self, data: Dict[str, Any]) -> Optional[str]:
        """
        Render a unit file or drop-in from ``UNIT_TPL``.

        The keys ``name`` and ``state`` are control fields and not rendered.
        The input is not modified, since it is part of ``module.params``.

        Args:
            data: Section definitions, optionally including ``name``/``state``.

        Returns:
            The rendered file content, or ``None`` if ``data`` is not a dict.
        """
        # self.module.log(msg=f"__template({data} ({type(data)}))")

        if isinstance(data, dict):
            from jinja2 import Template

            # work on a copy: the caller's dict is module.params and must stay intact
            data = {k: v for k, v in data.items() if k not in ("name", "state")}

            # self.module.log(msg=f"{data} ({type(data)})")

            tm = Template(UNIT_TPL, trim_blocks=True, lstrip_blocks=True)
            d = tm.render(item=data)
        else:
            d = None

        return d

    def _resolve_scope(
        self,
        scope: str,
        user: Optional[str],
        path: Optional[str],
        owner: Optional[str],
        group: Optional[str],
    ) -> Tuple[str, str, str]:
        """
        Resolve the base directory and ownership for the selected scope.

        Explicit values always win. Defaults are:

        - ``system``: ``/lib/systemd/system``, ``root:root``
        - ``user``: ``~<user>/.config/systemd/user``, owned by the user and
          its primary group (the numeric GID if the group has no name)

        Args:
            scope: ``system`` or ``user``.
            user: Target user, required for ``scope=user``.
            path: Explicit base directory.
            owner: Explicit file owner.
            group: Explicit file group.

        Returns:
            ``(base_path, owner, group)``

        Raises:
            SystemExit: Via ``module.fail_json()`` if ``scope=user`` and the
                user does not exist.
        """
        self.module.log(
            f"SystemdUnitFile::_resolve_scope(scope: {scope}, user: {user}, "
            f"path: {path}, owner: {owner}, group: {group})"
        )

        if scope == "user":
            try:
                pw = pwd.getpwnam(user)
            except KeyError:
                self.module.fail_json(
                    msg=f"scope=user requires an existing user, but '{user}' was not found."
                )

            try:
                primary_group = grp.getgrgid(pw.pw_gid).gr_name
            except KeyError:
                primary_group = str(pw.pw_gid)

            base_path = path or os.path.join(pw.pw_dir, ".config", "systemd", "user")
            owner = owner or user
            group = group or primary_group
        else:
            base_path = path or "/lib/systemd/system"
            owner = owner or "root"
            group = group or "root"

        return base_path, owner, group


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
        drop_ins=dict(required=False, default=[], type=list),
        unit_file=dict(required=False, default={}, type=dict),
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
