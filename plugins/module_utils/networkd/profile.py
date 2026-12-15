# (c) 2020-2026, Bodo Schulz <bodo@boone-schulz.de>
# Apache-2.0 (see LICENSE or https://opensource.org/license/apache-2-0)
# SPDX-License-Identifier: Apache-2.0

"""
Shared file handling for the ``networkd_profile`` and ``networkd_profiles``
modules. Writing goes through ``module_utils.unit_files.install_file`` (atomic,
check-mode aware, reconciles the file mode).
"""

from __future__ import annotations

from typing import Any

from ansible_collections.bodsch.systemd.plugins.module_utils.unit_files import (
    install_file,
    remove_file,
)

PROFILE_TYPES: tuple[str, ...] = ("link", "netdev", "network")


def is_valid_profile_name(name: str) -> bool:
    """
    Return True if ``name`` is a plain file basename.

    Rejects empty names, path separators, NUL bytes and ``.``/``..`` so a
    profile can never be written outside the target directory.
    """
    return bool(name) and "/" not in name and "\x00" not in name and name not in (".", "..")


def install_profile(module: Any, path: str, content: str, mode: str) -> dict[str, Any]:
    """
    Write a rendered profile if it differs and apply ``mode``.

    Owner and group are left as they are (profiles belong to root, which the
    module runs as). New parent directories get mode ``0755``; existing ones
    are not touched.

    Returns:
        ``changed``, ``msg`` and ``before`` (previous content, for diffs) as
        well as ``content_changed``.
    """
    res = install_file(module, path, content, owner=None, group=None, mode=mode)

    if not res["changed"]:
        msg = "Profile is unchanged."
    elif module.check_mode:
        msg = "Profile would be created." if res["created"] else "Profile would be updated."
    else:
        msg = "Profile was created." if res["created"] else "Profile was updated."

    return dict(
        changed=res["changed"],
        msg=msg,
        before=res["before"],
        content_changed=res["content_changed"],
    )


def remove_profile(module: Any, path: str) -> dict[str, Any]:
    """Remove a profile file if it exists (check-mode aware)."""
    if remove_file(module, path):
        return dict(changed=True, msg=f"Profile '{path}' was removed.")
    return dict(changed=False, msg=f"Profile '{path}' is already absent.")
