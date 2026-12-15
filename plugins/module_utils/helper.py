from __future__ import annotations

from typing import Any

from ansible_collections.bodsch.systemd.plugins.module_utils.static import (
    VALID_WEEKDAY_TOKENS,
    WEEKDAY_ALIASES,
)


def snake_to_systemd(key: str) -> str:
    """
    Convert a snake_case or mixed-style key into a systemd option name.

    Examples:
        "randomized_delay_sec" -> "RandomizedDelaySec"
        "WantedBy"             -> "WantedBy" (unchanged)

    Keys that are already written in CamelCase / systemd style are returned as-is.
    Falsy input is returned unchanged.
    """
    if not key:
        return key

    # already CamelCase/systemd-style: leave untouched
    if "_" not in key and any(c.isupper() for c in key[1:]):
        return key

    parts = str(key).split("_")

    return "".join(p.capitalize() for p in parts if p)


def bool_to_systemd(value: Any) -> str:
    """
    Normalize a Python boolean to a systemd boolean string.

    Args:
        value: Boolean value or any other type.

    Returns:
        "true" or "false" if value is a bool, otherwise str(value).
    """
    if isinstance(value, bool):
        return "true" if value else "false"

    return str(value)


def timer_component(
    value: Any,
    default: str = "*",
    pad_width: int | None = None,
) -> str:
    """
    Convert a single calendar component (year, month, day, hour, minute, second)
    to a systemd-compatible string.

    Supports:
      * None  -> default (usually "*")
      * str   -> returned unchanged (e.g. "*/15")
      * int   -> optionally zero-padded according to pad_width
      * list/tuple/set -> each element is converted individually and combined
                          as a comma-separated string

    Args:
        value: Component value or iterable of component values.
        default: Fallback value when value is None.
        pad_width: Optional zero-padding width for integer values.

    Returns:
        A normalized string representation usable in OnCalendar expressions.
    """
    if value is None:
        return default

    # already a complex expression like "*/15" etc.
    if isinstance(value, str):
        return value

    if isinstance(value, (list, tuple, set)):
        # treat each element individually, keep inner strings untouched
        parts: list[str] = []
        for v in value:
            if isinstance(v, str):
                parts.append(v)
            elif isinstance(v, int):
                if pad_width:
                    parts.append(f"{v:0{pad_width}d}")
                else:
                    parts.append(str(v))
            else:
                parts.append(str(v))

        return ",".join(parts)

    if isinstance(value, int):
        if pad_width:
            return f"{value:0{pad_width}d}"

        return str(value)

    # fallback
    return str(value)


# ISO 8601 weekday numbers (1 = Monday); 0 is accepted as Sunday as well.
# systemd itself only understands weekday names, so numbers are translated.
_NUMERIC_WEEKDAYS = {
    "0": "Sun",
    "1": "Mon",
    "2": "Tue",
    "3": "Wed",
    "4": "Thu",
    "5": "Fri",
    "6": "Sat",
    "7": "Sun",
}


def normalize_weekday_token(token: Any, module: Any = None) -> str:
    """
    Normalize a weekday specification for use in systemd calendar expressions.

    systemd only accepts English weekday names (``Mon`` .. ``Sun``, also
    long or lower-case forms), ranges (``Mon..Fri``) and comma separated
    lists (``Mon,Fri``) - verified with ``systemd-analyze calendar``.
    Numeric weekdays are rejected by systemd and therefore translated here.

    Accepted forms (each element of a list/range):
      * official tokens: ``"Mon"`` .. ``"Sun"``
      * aliases, case-insensitive: ``"monday"``, ``"THU"``, ...
      * ISO numbers ``1`` .. ``7`` (1 = Monday) and ``0`` (Sunday)
      * ranges ``"Mon..Fri"`` / ``"1..5"`` and lists ``"Mon,Fri"``

    Args:
        token: Weekday specification as provided by the caller.
        module: Optional AnsibleModule-like object used to report errors via
                ``module.fail_json(msg=..., value=token)``.

    Returns:
        The specification with every weekday written as a systemd name,
        e.g. ``"Mon..Fri"`` or ``"Mon,Wed"``.

    Raises:
        ValueError: If the specification is invalid (after ``fail_json``,
            if a module was given).
    """

    def fail(msg: str) -> None:
        if module is not None and hasattr(module, "fail_json"):
            module.fail_json(msg=msg, value=token)
        raise ValueError(msg)

    def single(raw: str) -> str:
        raw = raw.strip()
        if not raw:
            fail(f"invalid weekday specification {token!r}: empty weekday")
        if raw in VALID_WEEKDAY_TOKENS:
            return raw
        if raw in _NUMERIC_WEEKDAYS:
            return _NUMERIC_WEEKDAYS[raw]
        if raw.lower() in WEEKDAY_ALIASES:
            return WEEKDAY_ALIASES[raw.lower()]
        fail(
            f"unsupported weekday value '{raw}', expected one of "
            f"{sorted(VALID_WEEKDAY_TOKENS)}, 0..7 or a range like Mon..Fri"
        )
        return raw  # unreachable

    spec = str(token).strip()
    if not spec:
        fail("weekday token must not be empty")

    parts: list[str] = []
    for element in spec.split(","):
        bounds = element.split("..")
        if len(bounds) > 2:
            fail(f"invalid weekday range '{element.strip()}'")
        parts.append("..".join(single(bound) for bound in bounds))

    return ",".join(parts)
