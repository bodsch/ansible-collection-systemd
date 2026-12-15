# python 3 headers, required if submitting to Ansible
from __future__ import annotations

import re
from typing import Any

from ansible.utils.display import Display

display = Display()


class FilterModule:
    """systemd helpers for templates of this collection."""

    def filters(self) -> dict[str, Any]:
        """Return the filters provided by this plugin."""
        return {
            "service": self.get_service,
        }

    @staticmethod
    def get_service(
        data: dict[str, Any],
        search_for: str,
        unit_type: str = "service",
        state: str = "running",
    ) -> str:
        """
        Find a unit in ``ansible_facts.services`` and return its base name.

        ``search_for`` is a regular expression matched against the beginning
        of the unit names (``php`` matches ``php8.2-fpm.service``). Matching
        units are checked in alphabetical order; the first one in ``state``
        wins, so a stopped match does not hide a running one.

        Example::

            {{ ansible_facts.services | bodsch.systemd.service("php") }}
            -> "php8.2-fpm"

        Args:
            data: ``ansible_facts.services`` as gathered by ``service_facts``.
            search_for: Regular expression for the start of the unit name.
            unit_type: Unit suffix removed from the result.
            state: Required unit state (``running``, ``stopped``, ...).

        Returns:
            The unit name without the ``.<unit_type>`` suffix, or an empty
            string if no matching unit is in ``state``.
        """
        display.vv(
            f"bodsch.systemd.service(search_for: {search_for}, "
            f"unit_type: {unit_type}, state: {state})"
        )

        pattern = re.compile(f"^{search_for}")

        for key in sorted(data or {}):
            values = data[key]
            if not pattern.match(key) or not isinstance(values, dict):
                continue
            if values.get("state") == state:
                name = values.get("name", key).removesuffix(f".{unit_type}")
                display.vv(f"= result {name}")
                return name

        display.vv("= no matching unit")
        return ""
