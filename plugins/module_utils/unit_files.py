#!/usr/bin/python3

# (c) 2025, Bodo Schulz <bodo@boone-schulz.de>
# Apache-2.0 (see LICENSE or https://opensource.org/license/apache-2-0)
# SPDX-License-Identifier: Apache-2.0

"""
Shared file handling for modules that manage systemd unit files.

Used by ``unit_file`` and ``systemd_timer``:

- :func:`resolve_scope` - base directory and ownership for system/user scope
- :func:`ensure_directory` - create missing directories with target ownership
- :func:`install_file` - idempotent, atomic write incl. owner/group/mode
- :func:`remove_file` - check-mode aware removal
"""

from __future__ import annotations

import grp
import os
import pwd
import stat
from typing import Any

from ansible_collections.bodsch.core.plugins.module_utils.atomic_file import (
    AtomicFileWriter,
)

SYSTEM_UNIT_PATH = "/lib/systemd/system"
DEFAULT_FILE_MODE = 0o644
DEFAULT_DIRECTORY_MODE = "0755"


def resolve_scope(
    module: Any,
    scope: str,
    user: str | None,
    path: str | None,
    owner: str | None,
    group: str | None,
) -> tuple[str, str, str]:
    """
    Resolve base directory, owner and group for the selected scope.

    Explicit values always win. Defaults are:

    - ``system``: ``/lib/systemd/system``, ``root:root``
    - ``user``: ``~<user>/.config/systemd/user``, owned by the user and its
      primary group (the numeric GID if the group has no name)

    Args:
        module: The active AnsibleModule instance (used for ``fail_json``).
        scope: ``system`` or ``user``.
        user: Target user, required for ``scope=user``.
        path: Explicit base directory.
        owner: Explicit file owner.
        group: Explicit file group.

    Returns:
        ``(base_path, owner, group)``

    Raises:
        SystemExit: Via ``module.fail_json()`` if ``scope=user`` and the user
            does not exist.
    """
    if scope == "user":
        try:
            pw = pwd.getpwnam(user)
        except KeyError:
            module.fail_json(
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
        base_path = path or SYSTEM_UNIT_PATH
        owner = owner or "root"
        group = group or "root"

    return base_path, owner, group


def ensure_directory(
    module: Any,
    directory: str,
    owner: str | None,
    group: str | None,
    mode: str = DEFAULT_DIRECTORY_MODE,
) -> None:
    """
    Create a directory including missing parents with the target ownership.

    Unlike ``os.makedirs()`` alone, every directory that is newly created gets
    ``owner``, ``group`` and ``mode`` - so directories created below a user's
    home (``.config``, ``.config/systemd``, ...) belong to that user, not to
    root. Existing directories are not modified.

    Args:
        module: The active AnsibleModule instance.
        directory: The directory that must exist afterwards.
        owner: Owner for newly created directories.
        group: Group for newly created directories.
        mode: Mode for newly created directories.
    """
    to_create: list[str] = []
    current = directory

    while current and not os.path.isdir(current):
        to_create.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent

    # create from the top-most missing parent downwards
    for new_dir in reversed(to_create):
        os.makedirs(new_dir, exist_ok=True)
        module.set_owner_if_different(new_dir, owner, False)
        module.set_group_if_different(new_dir, group, False)
        module.set_mode_if_different(new_dir, mode, False)


def install_file(
    module: Any,
    path: str,
    content: str,
    owner: str | None,
    group: str | None,
    mode: str | None = None,
    overwrite: bool = True,
) -> dict[str, Any]:
    """
    Write ``content`` to ``path`` if it differs and reconcile owner/group/mode.

    - The content is written via ``AtomicFileWriter``: readers (e.g. systemd)
      see either the old or the new file, never a partially written one.
    - The file mode is set on the staged file before it replaces ``path``.
      Without that, the ``0600`` of the staging file would end up on ``path``.
      An existing file keeps its mode, a new file gets ``0644``; an explicit
      ``mode`` is applied afterwards.
    - Owner, group and ``mode`` are reconciled even if the content is
      unchanged.
    - If ``path`` exists and ``overwrite`` is false, it is left untouched.
    - In check mode nothing is written; the result reports what would change.

    Args:
        module: The active AnsibleModule instance.
        path: Destination file.
        content: Desired file content.
        owner: Desired owner.
        group: Desired group.
        mode: Desired mode (octal string or symbolic); ``None`` leaves the
            mode as described above.
        overwrite: Whether an existing file may be replaced.

    Returns:
        A dict with:

        - ``changed``: anything changed (or would change in check mode)
        - ``created``: the file did not exist before
        - ``content_changed``: the content differed
        - ``skipped``: the file exists and ``overwrite`` is false
        - ``before``: previous content (``""`` for a new or unreadable file)
    """
    exists = os.path.exists(path)

    result: dict[str, Any] = dict(
        changed=False,
        created=not exists,
        content_changed=False,
        skipped=False,
        before="",
    )

    if exists and not overwrite:
        result["skipped"] = True
        return result

    before = _read_text(path) if exists else None
    result["before"] = before or ""

    content_changed = before != content
    result["content_changed"] = content_changed

    if content_changed and not module.check_mode:
        staging_mode = (
            stat.S_IMODE(os.stat(path).st_mode) if exists else DEFAULT_FILE_MODE
        )

        # AtomicFileWriter would create missing parents without ownership
        ensure_directory(module, os.path.dirname(path), owner, group)

        with AtomicFileWriter(destination=path, mode="w", encoding="utf-8") as fh:
            fh.write(content)
            os.fchmod(fh.fileno(), staging_mode)

    attributes_changed = False

    # in check mode a new file does not exist yet - nothing to reconcile
    if os.path.exists(path):
        attributes_changed |= bool(module.set_owner_if_different(path, owner, False))
        attributes_changed |= bool(module.set_group_if_different(path, group, False))
        if mode is not None:
            attributes_changed |= bool(module.set_mode_if_different(path, mode, False))

    result["changed"] = content_changed or attributes_changed

    return result


def remove_file(module: Any, path: str) -> bool:
    """
    Remove ``path`` if it exists (check-mode aware).

    Args:
        module: The active AnsibleModule instance.
        path: File to remove.

    Returns:
        ``True`` if the file existed (and was removed unless in check mode).

    Raises:
        SystemExit: Via ``module.fail_json()`` if the removal fails.
    """
    if not os.path.exists(path):
        return False

    if not module.check_mode:
        try:
            os.remove(path)
        except OSError as e:
            module.fail_json(msg=f"Failed to remove {path}: {e}")

    return True


def _read_text(path: str) -> str | None:
    """
    Return the content of ``path``, or ``None`` if it cannot be read as UTF-8.

    ``None`` never equals the desired content, so an unreadable file is
    simply rewritten.
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError):
        return None
