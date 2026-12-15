#!/usr/bin/python

# (c) 2020-2026, Bodo Schulz <bodo@boone-schulz.de>
# Apache-2.0 (see LICENSE or https://opensource.org/license/apache-2-0)
# SPDX-License-Identifier: Apache-2.0

"""
Ansible module: bodsch.systemd.networkd_profile

Manages a single systemd-networkd profile file (.link / .netdev / .network).
Content is rendered from a structured dict (shared renderer with
``networkd_profiles``) and only written - atomically - when it differs from
the file on disk.
"""

from __future__ import annotations

import os
from typing import Any

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.bodsch.systemd.plugins.module_utils.networkd.profile import (
    PROFILE_TYPES,
    install_profile,
    is_valid_profile_name,
    remove_profile,
)
from ansible_collections.bodsch.systemd.plugins.module_utils.networkd.renderer import (
    NetworkdRenderer,
)

# ---------------------------------------------------------------------------------------

DOCUMENTATION = """
module: networkd_profile
author:
  - Bodo 'bodsch' Schulz (@bodsch)
short_description: Creates a systemd-networkd profile file (.link / .netdev / .network).
version_added: 1.3.0

description:
  - Creates, updates or removes a single systemd-networkd profile file.
  - Supports the three profile types C(link), C(netdev) and C(network).
  - The INI/unit-style content is rendered from a plain dict and only
    written when it differs from the file on disk. The file is replaced
    atomically, so systemd-networkd never reads a partially written file.
  - C(mode) is also applied when the content is unchanged.

options:
  name:
    description:
      - Base name of the profile file (without extension).
      - Must not contain path separators.
    type: str
    required: true
  profile_type:
    description:
      - Type of profile. Selects the file extension appended to C(name).
    type: str
    choices: [ link, netdev, network ]
    required: true
  state:
    description:
      - Whether the profile should exist (C(present)) or not (C(absent)).
    type: str
    choices: [ absent, present ]
    default: present
  description:
    description:
      - Free-form header placed at the top of the file.
      - Lines without a leading C(#) are auto-prefixed so the result is
        always a valid comment block.
    type: str
  config:
    description:
      - The profile configuration.
      - Top-level keys are section names (C(Match), C(Network), C(NetDev) ...)
        and are written verbatim - casing matters.
      - A section value may be a dict (single occurrence) or a list of dicts
        (multiple occurrences, e.g. several C([Address]) blocks).
      - Values may be scalars (string, int, bool) or lists of scalars.
      - List values are expanded to repeated C(Key=Value) lines as required
        by systemd-networkd (e.g. multiple C(DNS) entries).
      - Booleans are rendered lower-case (C(true)/C(false)).
      - An empty string C("") renders as C(Key=) to reset a list value.
      - C(None)/null values are skipped, allowing optional placeholders.
    type: dict
    default: {}
  directory:
    description:
      - Target directory where profile files are written.
      - Created with mode C(0755) if missing; an existing directory is not
        modified.
    type: path
    default: /etc/systemd/network
  mode:
    description:
      - File mode of the resulting profile (octal string).
    type: str
    default: "0644"
"""

EXAMPLES = """
- name: Create a .network profile
  bodsch.systemd.networkd_profile:
    name: etx0
    profile_type: network
    state: present
    description: Static configuration for etx0
    config:
      Match:
        Name: etx0
      Network:
        DHCP: false
        IPv6AcceptRouterAdvertisements: false
        Domains: your.tld
        DNS:
          - 1.1.1.1
          - 141.1.1.1
        Address:
          - "192.0.2.176/24"
          - "2001:db8::302/64"
        Gateway:
          - "192.0.2.1"
          - "2001:db8::1"

- name: Create a bridge .netdev profile
  bodsch.systemd.networkd_profile:
    name: br0
    profile_type: netdev
    config:
      NetDev:
        Name: br0
        Kind: bridge

- name: Remove an obsolete profile
  bodsch.systemd.networkd_profile:
    name: legacy0
    profile_type: network
    state: absent
"""

RETURN = """
changed:
  description: Whether the on-disk file was modified.
  type: bool
  returned: always
failed:
  description: Whether the module run failed.
  type: bool
  returned: always
msg:
  description: Human-readable status message.
  type: str
  returned: always
path:
  description: Absolute path of the target profile file.
  type: str
  returned: always
diff:
  description: Previous and new content of the profile.
  type: dict
  returned: when the content changed and diff mode is enabled (C(--diff))
"""

# ---------------------------------------------------------------------------------------


class NetworkdProfile:
    """
    Generate and manage a single systemd-networkd profile file.

    The class is stateless beyond the parameters passed in by the
    ``AnsibleModule``. ``run()`` is the only public entry point and yields a
    dict that is suitable as input for ``module.exit_json``.
    """

    VALID_TYPES: tuple[str, ...] = PROFILE_TYPES

    def __init__(self, module: AnsibleModule) -> None:
        """
        Initialize the worker.

        :param module: The active AnsibleModule instance.
        """
        self.module: AnsibleModule = module

        self.name: str = module.params["name"]
        self.profile_type: str = module.params["profile_type"]
        self.state: str = module.params["state"]
        self.description: str | None = module.params.get("description")
        self.config: dict[str, Any] = module.params.get("config") or {}
        self.directory: str = module.params["directory"]
        self.mode: str = module.params["mode"]

    # -- public API ----------------------------------------------------------------------

    def run(self) -> dict[str, Any]:
        """
        Execute the requested action (``present``/``absent``).

        :returns: Dict with ``changed``, ``failed``, ``msg``, ``path`` and,
                  in diff mode, ``diff``.
        """
        if not is_valid_profile_name(self.name):
            self.module.fail_json(msg=f"Invalid profile name: {self.name!r}")

        target: str = os.path.join(self.directory, f"{self.name}.{self.profile_type}")

        if self.state == "absent":
            result = remove_profile(self.module, target)
        else:
            result = self._create(target)

        result["path"] = target
        result["failed"] = False
        return result

    # -- internals -----------------------------------------------------------------------

    def _create(self, target: str) -> dict[str, Any]:
        """
        Render the profile and install it when the content differs.

        :param target: Absolute path of the destination file.
        :returns: Result dict.
        """
        if not self.config:
            self.module.fail_json(
                msg="parameter 'config' must not be empty when state=present"
            )

        try:
            rendered: str = NetworkdRenderer.render(self.config, self.description)
        except ValueError as exc:
            self.module.fail_json(msg=f"profile {self.name!r}: {exc}")

        res = install_profile(self.module, target, rendered, self.mode)

        result: dict[str, Any] = dict(changed=res["changed"], msg=res["msg"])
        if res["content_changed"] and self.module._diff:
            result["diff"] = dict(before=res["before"], after=rendered)

        return result


# ---------------------------------------------------------------------------------------


def main() -> None:
    """
    Module entry point. Wires up the argument spec and delegates to
    :class:`NetworkdProfile`.
    """
    argument_spec: dict[str, Any] = dict(
        name=dict(required=True, type="str"),
        profile_type=dict(
            required=True,
            type="str",
            choices=list(NetworkdProfile.VALID_TYPES),
        ),
        state=dict(
            required=False,
            type="str",
            default="present",
            choices=["absent", "present"],
        ),
        description=dict(required=False, type="str", default=None),
        config=dict(required=False, type="dict", default={}),
        directory=dict(required=False, type="path", default="/etc/systemd/network"),
        mode=dict(required=False, type="str", default="0644"),
    )

    module = AnsibleModule(
        argument_spec=argument_spec,
        supports_check_mode=True,
    )

    worker = NetworkdProfile(module)
    result = worker.run()
    module.exit_json(**result)


if __name__ == "__main__":
    main()
