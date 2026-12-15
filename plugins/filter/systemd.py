# python 3 headers, required if submitting to Ansible
from __future__ import annotations

import re
from typing import Any

from ansible.errors import AnsibleFilterError
from ansible.module_utils.parsing.convert_bool import boolean
from ansible.utils.display import Display

display = Display()


class FilterModule:
    """systemd helpers for templates of this collection."""

    def filters(self) -> dict[str, Any]:
        """Return the filters provided by this plugin."""
        return {
            "service": self.get_service,
            "service_settings": self.service_settings,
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

    @staticmethod
    def service_settings(custom: Any, defaults: Any = None) -> dict[str, Any]:
        """
        Merge user settings for a service with the role defaults.

        Meant for role variables like ``systemd_homed_system_service`` that a
        user may set only partially - Ansible replaces such dicts instead of
        merging them, so ``{enabled: false}`` alone would lose every other key.

        Rules:
          * keys from ``custom`` override ``defaults`` (shallow merge)
          * ``enabled`` accepts Ansible booleans (``yes``/``no``, ...) and is
            returned as ``bool``; without any value it is ``True``
          * ``state``:
              - a ``state`` set in ``custom`` always wins
              - if ``custom`` sets ``enabled`` but no ``state``, the state
                follows it: ``started`` when enabled, ``stopped`` when not -
                switching a service off also stops it
              - if ``custom`` sets neither, the ``state`` from ``defaults`` is
                used, or derived from ``enabled`` if the defaults have none

        Example::

            systemd_homed_system_service: >-
              {{ systemd_homed_system_service
                 | bodsch.systemd.service_settings(systemd_defaults_homed_system_service) }}

            {enabled: false} + {service: systemd-homed, enabled: true}
            -> {service: systemd-homed, enabled: false, state: stopped}

        Args:
            custom: User settings (dict or ``None``).
            defaults: Role defaults (dict or ``None``).

        Returns:
            A new dict; neither argument is modified.

        Raises:
            AnsibleFilterError: If an argument is not a dict or ``enabled``
                is not a boolean.
        """
        custom = {} if custom is None else custom
        defaults = {} if defaults is None else defaults

        for name, value in (("settings", custom), ("defaults", defaults)):
            if not isinstance(value, dict):
                raise AnsibleFilterError(
                    f"service_settings: {name} must be a dict, got {type(value).__name__}"
                )

        merged: dict[str, Any] = {**defaults, **custom}

        try:
            enabled = boolean(merged.get("enabled", True), strict=True)
        except TypeError as exc:
            raise AnsibleFilterError(
                f"service_settings: 'enabled' must be a boolean: {exc}"
            ) from exc

        merged["enabled"] = enabled

        if "state" not in custom and ("enabled" in custom or "state" not in defaults):
            merged["state"] = "started" if enabled else "stopped"

        return merged
