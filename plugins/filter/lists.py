# python 3 headers, required if submitting to Ansible
from __future__ import annotations

from typing import Any


class FilterModule:
    """List helpers for templates of this collection."""

    def filters(self) -> dict[str, Any]:
        """Return the filters provided by this plugin."""
        return {
            "valid_list": self.valid_list,
        }

    @staticmethod
    def valid_list(data: Any, valid_entries: list[str]) -> list[str]:
        """
        Keep only the values of ``data`` that are contained in ``valid_entries``.

        The order of ``data`` is preserved - it matters e.g. for
        ``SuspendState=`` or ``HibernateMode=``, where systemd-sleep tries the
        values in turn. Duplicates are dropped; neither argument is modified.

        Example::

            {{ ["freeze", "bogus", "mem"] | bodsch.systemd.valid_list(["mem", "disk", "freeze"]) }}
            -> ["freeze", "mem"]

        Args:
            data: A list of values, or a string with whitespace separated values.
            valid_entries: The allowed values.

        Returns:
            The allowed values of ``data`` in their original order; an empty
            list for any other input type.
        """
        if isinstance(data, str):
            data = data.split()
        if not isinstance(data, (list, tuple)):
            return []

        allowed = set(valid_entries or [])
        result: list[str] = []
        for item in data:
            if item in allowed and item not in result:
                result.append(item)
        return result
