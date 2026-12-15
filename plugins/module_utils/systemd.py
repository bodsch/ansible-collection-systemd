"""
High-level systemd D-Bus client with regex matching for services, sockets and
timers.

Used by the ``service_info`` and ``systemd_timer`` modules. Every client opens
its own private bus connection, so closing one client never affects another.

Dependencies (Debian/Ubuntu):
    sudo apt-get install python3-dbus python3-gi

The module can be imported without ``python3-dbus`` (``HAS_DBUS`` is then
False); only creating a :class:`SystemdClient` requires it.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

try:
    import dbus
    import dbus.bus
    from dbus import Interface
    from dbus.exceptions import DBusException

    HAS_DBUS = True
    DBUS_IMPORT_ERROR: str | None = None
except ImportError as exc:  # pragma: no cover - depends on the target host
    dbus = None  # type: ignore
    Interface = None  # type: ignore
    HAS_DBUS = False
    DBUS_IMPORT_ERROR = str(exc)

    class DBusException(Exception):  # type: ignore[no-redef]
        """Placeholder so ``except DBusException`` stays valid without dbus."""

try:
    from dbus.mainloop.glib import DBusGMainLoop  # type: ignore
    from gi.repository import GLib  # type: ignore
except Exception:  # pragma: no cover
    DBusGMainLoop = None  # type: ignore
    GLib = None  # type: ignore

SERVICE = "org.freedesktop.systemd1"
MANAGER_PATH = "/org/freedesktop/systemd1"
IFACE_MANAGER = "org.freedesktop.systemd1.Manager"
IFACE_PROPS = "org.freedesktop.DBus.Properties"
IFACE_UNIT = "org.freedesktop.systemd1.Unit"
IFACE_SERVICE = "org.freedesktop.systemd1.Service"
IFACE_JOB = "org.freedesktop.systemd1.Job"

ENABLED_STATES = {"enabled", "enabled-runtime", "linked", "linked-runtime", "alias"}
MASKED_STATES = {"masked", "masked-runtime"}

# D-Bus errors meaning "this job object does not exist (any more)"
JOB_GONE_ERRORS = {
    "org.freedesktop.DBus.Error.UnknownObject",
    "org.freedesktop.systemd1.NoSuchJob",
}

# ---------- Exceptions ----------


class SystemdError(Exception):
    """Base exception type for all SystemdClient-related errors."""


class UnitNotFoundError(SystemdError):
    """Raised when a requested unit or unit file is not known to systemd."""


class AccessDeniedError(SystemdError):
    """Raised when access is denied (e.g. PolicyKit / missing root privileges)."""


class JobFailedError(SystemdError):
    """Raised when a systemd job finishes or is reported with a failure state."""


class DBusIOError(SystemdError):
    """Raised for generic D-Bus or transport-level errors."""


def _map_dbus_error(e: DBusException, ctx: str = "") -> SystemdError:
    """
    Map a raw DBusException to a more specific SystemdError subclass.

    Args:
        e: Original DBusException instance.
        ctx: Optional context string to prefix the error message with.

    Returns:
        One of UnitNotFoundError, AccessDeniedError, JobFailedError or DBusIOError.
    """
    name = _dbus_name(e)
    msg = f"{ctx}: {e}" if ctx else str(e)
    if name in (
        "org.freedesktop.systemd1.NoSuchUnit",
        "org.freedesktop.DBus.Error.UnknownObject",
        "org.freedesktop.DBus.Error.FileNotFound",
    ):
        return UnitNotFoundError(msg)

    if name in (
        "org.freedesktop.DBus.Error.AccessDenied",
        # polkit would have to ask interactively, e.g. when not running as root
        "org.freedesktop.DBus.Error.InteractiveAuthorizationRequired",
    ):
        return AccessDeniedError(msg)

    if name == "org.freedesktop.systemd1.JobFailed":
        return JobFailedError(msg)

    return DBusIOError(msg)


def _dbus_name(e: DBusException) -> str:
    """Return the D-Bus error name of ``e`` (empty string if unavailable)."""
    return getattr(e, "get_dbus_name", lambda: "")() or ""


# ---------- Helpers ----------


def _py(v: Any) -> Any:
    """
    Convert dbus.* types into plain Python types (recursively).

    ``dbus.Array`` becomes ``list``, ``dbus.Struct`` becomes ``tuple`` and
    ``dbus.Dictionary`` becomes ``dict``, so results can be serialised and
    compared without dbus-python specifics.
    """
    if isinstance(v, (dbus.String, dbus.ObjectPath)):
        return str(v)

    if isinstance(
        v, (dbus.Int16, dbus.Int32, dbus.Int64, dbus.UInt16, dbus.UInt32, dbus.UInt64)
    ):
        return int(v)

    if isinstance(v, dbus.Boolean):
        return bool(v)

    if isinstance(v, dbus.Double):
        return float(v)

    if isinstance(v, (dbus.ByteArray, bytes, bytearray)):
        return bytes(v)

    if isinstance(v, dict):  # incl. dbus.Dictionary
        return {_py(k): _py(val) for k, val in v.items()}

    if isinstance(v, tuple):  # incl. dbus.Struct
        return tuple(_py(x) for x in v)

    if isinstance(v, list):  # incl. dbus.Array
        return [_py(x) for x in v]

    return v


def _basename_or_name(s: str) -> str:
    """
    Return the basename of a path or the input string if it contains no slash.
    """
    return os.path.basename(s) if "/" in s else s


def _kind_from_name(name: str) -> str:
    """
    Extract the unit type (suffix) from a unit name, e.g. 'ssh.service' -> 'service'.
    """
    return name.split(".")[-1] if "." in name else ""


# ---------- Data ----------


@dataclass(frozen=True)
class Unit:
    """Single row returned from Manager.ListUnits()."""

    name: str
    description: str
    load_state: str
    active_state: str
    sub_state: str
    followed: str
    object_path: str
    job_id: int
    job_type: str
    job_path: str


@dataclass(frozen=True)
class UnitFile:
    """Single row returned from Manager.ListUnitFiles()."""

    path: str
    state: str  # enabled, disabled, masked, ...


@dataclass(frozen=True)
class InstallChange:
    """Install-time change as reported by (Un)Mask/(Dis|En)ableUnitFiles()."""

    type: str
    file: str
    destination: str


@dataclass(frozen=True)
class UnitStatus:
    """
    Combined view of runtime unit status and install-time unit file state.

    This structure merges data from ListUnits() and ListUnitFiles() and is used
    by match_units() to represent both active and inactive units.
    """

    name: str
    kind: str  # service|socket|timer|...
    description: str
    active_state: str  # active|inactive|failed|...
    sub_state: str  # running|dead|...
    unit_file_state: str | None  # enabled|disabled|masked|generated|transient|None
    load_state: str | None  # loaded|not-found|...
    is_enabled: bool  # True if effectively enabled (see ENABLED_STATES)
    is_masked: bool  # True if masked/masked-runtime


# ---------- Client ----------


class SystemdClient:
    """
    High-level wrapper around the org.freedesktop.systemd1 D-Bus API.

    The client exposes convenience methods for common lifecycle actions
    (start/stop/restart), querying unit state and matching units via regular
    expressions. It can be used against the system or per-user systemd manager.
    """

    def __init__(self, *, user_manager: bool = False, use_glib: bool = False) -> None:
        """
        Create a new SystemdClient instance and connect to the systemd manager.

        Args:
            user_manager:
                If True, connect to the per-user systemd manager of the user
                the process runs as (see :meth:`_connect`). If False (default),
                connect to the system-wide manager on the system bus.
            use_glib:
                If True, initialise a GLib main loop and prefer a signal-based
                waiting strategy for jobs (wait_job). If False, a pure
                polling-based approach (wait_job_poll) is used instead.

        Raises:
            SystemdError: If ``python3-dbus`` is missing, or if
                ``user_manager`` is set and no user bus exists.
        """
        if not HAS_DBUS:
            raise SystemdError(
                f"the python3-dbus library is required: {DBUS_IMPORT_ERROR}"
            )

        self._glib_enabled = bool(use_glib)

        if use_glib:
            if DBusGMainLoop is None:
                raise RuntimeError(
                    "GLib is not available. Install 'python3-gi' and 'python3-dbus'."
                )
            DBusGMainLoop(set_as_default=True)

        self._bus = self._connect(user_manager)
        self._mgr_obj = self._bus.get_object(SERVICE, MANAGER_PATH)
        self._manager: Interface = Interface(self._mgr_obj, IFACE_MANAGER)
        self._signals_enabled = False
        self._signal_handlers: list[tuple[Callable, dict[str, Any]]] = []
        self._unit_props_cache: dict[str, Interface] = {}

    @staticmethod
    def _connect(user_manager: bool) -> Any:
        """
        Open a private connection to the system or the user bus.

        Private connections are used because dbus.SystemBus()/SessionBus()
        otherwise return a process-wide shared connection, and close() would
        tear it down for every other user of it as well.

        For the user manager, ``DBUS_SESSION_BUS_ADDRESS`` is used if set.
        Ansible usually runs without a login session (``become_user``, SSH),
        so - like ``ansible.builtin.systemd`` - the socket is otherwise looked
        up at ``$XDG_RUNTIME_DIR/bus`` or ``/run/user/<euid>/bus``.

        Raises:
            SystemdError: If no user bus socket exists.
        """
        if not user_manager:
            return dbus.SystemBus(private=True)

        if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            return dbus.SessionBus(private=True)

        runtime_dir = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.geteuid()}"
        socket = os.path.join(runtime_dir, "bus")

        if not os.path.exists(socket):
            raise SystemdError(
                f"user manager bus not found at {socket}. The module has to run as "
                "the target user (become_user) and that user's systemd instance "
                "must be running (active session or 'loginctl enable-linger <user>')."
            )

        return dbus.bus.BusConnection(f"unix:path={socket}")

    def __enter__(self) -> SystemdClient:
        """Allow use as a context manager that auto-closes the D-Bus connection."""
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        """Close the underlying D-Bus connection when leaving the context."""
        self.close()

    def close(self) -> None:
        """
        Unregister signal handlers and close the D-Bus connection.

        Handlers are removed first, while the connection is still open. Safe
        to call multiple times; the client cannot be used afterwards.
        """
        bus = getattr(self, "_bus", None)
        if bus is None:
            return

        for func, kwargs in self._signal_handlers:
            try:
                bus.remove_signal_receiver(func, **kwargs)
            except Exception:
                pass

        self._signal_handlers.clear()
        self._unit_props_cache.clear()

        try:
            bus.close()
        except Exception:
            pass

        self._bus = None

    # --------- Existence / Status ---------

    def exists(self, unit: str, *, installed_ok: bool = True) -> bool:
        """
        Check whether a unit exists.

        A unit counts as existing if it is currently loaded or if a unit file
        for it exists on disk. When installed_ok is False, only a loaded unit
        counts as existing. Any D-Bus error is treated as "does not exist".
        """
        try:
            self._manager.GetUnit(unit)  # loaded?
            return True
        except DBusException:
            if not installed_ok:
                return False
            try:
                self._manager.GetUnitFileState(unit)  # unit file present?
                return True
            except DBusException:
                return False

    def ensure_loaded(self, unit: str) -> str:
        """
        Ensure that a unit is loaded and return its D-Bus object path.

        The method first tries GetUnit() and falls back to LoadUnit() if
        the unit is not currently loaded.

        Raises:
            SystemdError: If the unit cannot be loaded.
        """
        return self._get_unit_path(unit)

    def is_active(self, unit: str) -> bool:
        """
        Return True if the unit's ActiveState is 'active'.

        Unknown units are reported as inactive.
        """
        return self.active_state(unit, default="inactive") == "active"

    def active_state(self, unit: str, *, default: str | None = None) -> str:
        """
        Return the unit's ActiveState.

        Note that systemd loads unknown units on demand (``LoadUnit``) and
        reports them with LoadState ``not-found`` and ActiveState
        ``inactive``; ``UnitNotFoundError`` is therefore only raised if the
        unit cannot be resolved at all.

        Args:
            unit: Unit name, e.g. 'ssh.service'.
            default: Value returned instead of raising UnitNotFoundError.

        Raises:
            UnitNotFoundError: If the unit cannot be resolved and no default
                is set.
        """
        try:
            return self._get_unit_prop_str(unit, "ActiveState")
        except UnitNotFoundError:
            if default is not None:
                return default
            raise

    def sub_state(self, unit: str, *, default: str | None = None) -> str:
        """
        Return the unit's SubState.

        Note that systemd loads unknown units on demand (``LoadUnit``) and
        reports them with LoadState ``not-found`` and ActiveState
        ``inactive``; ``UnitNotFoundError`` is therefore only raised if the
        unit cannot be resolved at all.

        Args:
            unit: Unit name, e.g. 'ssh.service'.
            default: Value returned instead of raising UnitNotFoundError.

        Raises:
            UnitNotFoundError: If the unit cannot be resolved and no default
                is set.
        """
        try:
            return self._get_unit_prop_str(unit, "SubState")
        except UnitNotFoundError:
            if default is not None:
                return default
            raise

    def get_unit_properties(
        self, unit: str, keys: Iterable[str] | None = None
    ) -> dict[str, Any]:
        """
        Fetch selected properties of a unit object.

        Args:
            unit: Unit name, e.g. 'ssh.service'.
            keys: Iterable of property names to retrieve. If omitted, a useful
                default set of properties is returned.

        Returns:
            Mapping from property name to converted Python value.
        """
        default = (
            "Id",
            "Description",
            "LoadState",
            "ActiveState",
            "SubState",
            "FragmentPath",
            "UnitFileState",
            "InactiveEnterTimestamp",
            "ActiveEnterTimestamp",
        )
        wanted = list(keys) if keys else list(default)
        props = self._props_iface_for_unit(unit)
        try:
            return {k: _py(props.Get(IFACE_UNIT, k)) for k in wanted}
        except DBusException as e:
            raise _map_dbus_error(e, f"Get({unit})")

    def get_service_properties(
        self, unit: str, keys: Iterable[str] | None = None
    ) -> dict[str, Any]:
        """
        Fetch selected properties from the Service interface for a unit.

        Args:
            unit: Unit name, e.g. 'ssh.service'.
            keys: Iterable of property names on org.freedesktop.systemd1.Service.
                If omitted, a small default subset is requested.

        Returns:
            Mapping from property name to converted Python value. Properties that
            cannot be retrieved are silently omitted from the result.
        """
        props = self._props_iface_for_unit(unit)
        default = ("ExecMainPID", "ExecMainStatus", "MainPID", "Type", "Restart")
        wanted = list(keys) if keys else list(default)
        out: dict[str, Any] = {}
        for k in wanted:
            try:
                out[k] = _py(props.Get(IFACE_SERVICE, k))
            except DBusException:
                pass
        return out

    # --------- Lifecycle ---------

    def start(self, unit: str, mode: str = "replace") -> str:
        """Start a unit (Manager.StartUnit). Returns the job object path."""
        return self._job("StartUnit", unit, mode)

    def stop(self, unit: str, mode: str = "replace") -> str:
        """Stop a unit (Manager.StopUnit). Returns the job object path."""
        return self._job("StopUnit", unit, mode)

    def restart(self, unit: str, mode: str = "replace") -> str:
        """Restart a unit (Manager.RestartUnit). Returns the job object path."""
        return self._job("RestartUnit", unit, mode)

    def reload(self, unit: str, mode: str = "replace") -> str:
        """Reload a unit (Manager.ReloadUnit). Returns the job object path."""
        return self._job("ReloadUnit", unit, mode)

    def reload_or_restart(self, unit: str, mode: str = "replace") -> str:
        """
        Reload or restart a unit (Manager.ReloadOrRestartUnit).

        Returns:
            The D-Bus job object path.
        """
        return self._job("ReloadOrRestartUnit", unit, mode)

    def reset_failed(self, unit: str | None = None) -> None:
        """
        Clear failed state for one unit or for all units.

        Args:
            unit: Optional unit name. If None, ResetFailed() is called and all
                failed states are cleared.
        """
        try:
            (
                self._manager.ResetFailed()
                if unit is None
                else self._manager.ResetFailedUnit(unit)
            )
        except DBusException as e:
            raise _map_dbus_error(e, f"ResetFailed({unit or ''})")

    # Polling-based variant used when GLib is not available or disabled.
    def wait_job_poll(
        self,
        job_path: str,
        *,
        unit: str | None = None,
        job_type: str | None = None,
        timeout_sec: float | None = None,
        raise_on_fail: bool = True,
        poll_interval: float = 0.1,
    ) -> str:
        """
        Wait for completion of a systemd job by polling its state.

        Args:
            job_path: D-Bus object path of the job.
            unit: Unit the job belongs to. Needed if the job may already be
                finished when waiting starts (fast jobs, e.g. starting an
                already running unit): its properties can then no longer be
                read. The ``*_wait()`` helpers always pass it.
            job_type: Job type (``start``, ``stop``, ...); read from the job
                if possible, otherwise this value is used.
            timeout_sec: Optional timeout in seconds. ``None`` waits
                indefinitely, ``0`` does not wait at all.
            raise_on_fail: If True, raise JobFailedError on failed or timed-out
                jobs. If False, return "failed" or "timeout-wait" instead.
            poll_interval: Time in seconds between poll iterations.

        Returns:
            One of "done", "failed" or "timeout-wait".

        Raises:
            SystemdError: If the job cannot be inspected and ``unit`` is not
                given.

        Note:
            Without GLib signals, result details like "canceled", "dependency",
            "timeout" or "skipped" cannot be distinguished precisely. The method
            relies on unit state and, for oneshot services, ExecMainStatus.
        """
        props = Interface(self._bus.get_object(SERVICE, job_path), IFACE_PROPS)

        finished = False
        try:
            job_type = str(props.Get(IFACE_JOB, "JobType"))
            unit_name, _unit_path = props.Get(IFACE_JOB, "Unit")  # (s,o)
            unit = str(unit_name)
        except DBusException as e:
            if _dbus_name(e) not in JOB_GONE_ERRORS or unit is None:
                raise _map_dbus_error(e, f"JobProps({job_path})")
            finished = True  # finished before it could be inspected

        deadline = time.monotonic() + timeout_sec if timeout_sec is not None else None

        while not finished:
            if deadline is not None and time.monotonic() >= deadline:
                if raise_on_fail:
                    raise JobFailedError(f"job {job_path} result=timeout-wait")
                return "timeout-wait"
            try:
                # as long as 'State' can be read, the job still exists
                props.Get(IFACE_JOB, "State")  # 'waiting'|'running'
            except DBusException as e:
                if _dbus_name(e) in JOB_GONE_ERRORS:
                    break
                raise _map_dbus_error(e, f"JobPoll({job_path})")
            time.sleep(poll_interval)

        return self._job_outcome(job_path, unit, job_type, raise_on_fail)

    def _job_outcome(
        self, job_path: str, unit: str, job_type: str | None, raise_on_fail: bool
    ) -> str:
        """
        Derive the result of a finished job from the unit state (heuristic).

        A stop job succeeded if the unit is not active. Any other job succeeded
        if the unit is active, or - for oneshot services - if ExecMainStatus
        is 0; anything not explicitly failed also counts as success.

        Returns:
            "done" or "failed" (the latter only if ``raise_on_fail`` is False).

        Raises:
            JobFailedError: If the job failed and ``raise_on_fail`` is True.
        """
        try:
            state = self.active_state(unit, default="inactive")
        except SystemdError:
            state = "failed"

        if job_type == "stop":
            ok = state in ("inactive", "failed")
        elif state == "active":
            ok = True
        else:
            sp = self.get_service_properties(unit, keys=("Type", "ExecMainStatus"))
            if str(sp.get("Type", "")) == "oneshot":
                ok = int(sp.get("ExecMainStatus", 0)) == 0
            else:
                ok = state != "failed"

        if not ok:
            if raise_on_fail:
                raise JobFailedError(f"job {job_path} result=failed")
            return "failed"

        return "done"

    def wait_job(
        self,
        job_path: str,
        *,
        unit: str | None = None,
        job_type: str | None = None,
        timeout_sec: float | None = None,
        raise_on_fail: bool = True,
    ) -> str:
        """
        Wait for completion of a systemd job using GLib JobRemoved signals.

        This method is used when use_glib=True and GLib is available. It listens
        for the Manager.JobRemoved signal and derives the job result from the
        'result' argument.

        If the job is already gone once the signal handler is registered, its
        JobRemoved signal has been missed; the result is then evaluated like
        in :meth:`wait_job_poll` instead of waiting forever.

        Args:
            job_path: D-Bus object path of the job.
            unit: Unit the job belongs to, see :meth:`wait_job_poll`.
            job_type: Job type, see :meth:`wait_job_poll`.
            timeout_sec: Optional timeout in seconds. If None, wait indefinitely.
            raise_on_fail: If True, raise JobFailedError for all results other
                than "done" or a local timeout.

        Returns:
            "done" on success, "failed" on error or "timeout-wait" if the local
            wait timeout expires.
        """
        def _poll() -> str:
            return self.wait_job_poll(
                job_path,
                unit=unit,
                job_type=job_type,
                timeout_sec=timeout_sec,
                raise_on_fail=raise_on_fail,
            )

        if GLib is None:
            # Defensive fallback; normally guarded by _wait_job_dispatch.
            return _poll()

        if not self._signals_enabled:
            # If subscription is not possible, fall back to polling.
            try:
                self.subscribe()
            except SystemdError:
                return _poll()

        result_holder: dict[str, str | None] = {"result": None}
        loop = GLib.MainLoop()

        def _on_job_removed(job_id, job_path_signal, unit, result) -> None:
            if str(job_path_signal) != job_path:
                return
            result_holder["result"] = str(result)
            loop.quit()

        receiver = dict(
            signal_name="JobRemoved",
            dbus_interface=IFACE_MANAGER,
            path=MANAGER_PATH,
        )
        self._bus.add_signal_receiver(_on_job_removed, **receiver)

        def _remove_receiver() -> None:
            try:
                self._bus.remove_signal_receiver(_on_job_removed, **receiver)
            except Exception:
                pass

        # The job may have finished between its creation and the registration
        # above - then JobRemoved was already emitted and will never arrive.
        if not self._job_exists(job_path):
            _remove_receiver()
            return _poll()

        def _on_timeout() -> bool:
            if result_holder["result"] is not None:
                return False
            result_holder["result"] = "timeout-wait"
            loop.quit()
            return False

        if timeout_sec is not None:
            GLib.timeout_add(int(timeout_sec * 1000), _on_timeout)

        try:
            loop.run()
        finally:
            _remove_receiver()

        result = result_holder["result"] or "failed"
        if result == "timeout-wait":
            if raise_on_fail:
                raise JobFailedError(f"job {job_path} result=timeout-wait")
            return "timeout-wait"

        if result != "done":
            if raise_on_fail:
                raise JobFailedError(f"job {job_path} result={result}")
            return "failed"

        return "done"

    # --------- Lifecycle (blocking until the job has finished) ---------
    #
    # See wait_job_poll() / wait_job() for timeout_sec and raise_on_fail.

    def start_wait(
        self,
        unit: str,
        mode: str = "replace",
        *,
        timeout_sec: float | None = None,
        raise_on_fail: bool = True,
    ) -> str:
        """Start a unit and wait for the job to finish."""
        return self._job_wait("StartUnit", "start", unit, mode, timeout_sec, raise_on_fail)

    def stop_wait(
        self,
        unit: str,
        mode: str = "replace",
        *,
        timeout_sec: float | None = None,
        raise_on_fail: bool = True,
    ) -> str:
        """Stop a unit and wait for the job to finish."""
        return self._job_wait("StopUnit", "stop", unit, mode, timeout_sec, raise_on_fail)

    def restart_wait(
        self,
        unit: str,
        mode: str = "replace",
        *,
        timeout_sec: float | None = None,
        raise_on_fail: bool = True,
    ) -> str:
        """Restart a unit and wait for the job to finish."""
        return self._job_wait(
            "RestartUnit", "restart", unit, mode, timeout_sec, raise_on_fail
        )

    def reload_wait(
        self,
        unit: str,
        mode: str = "replace",
        *,
        timeout_sec: float | None = None,
        raise_on_fail: bool = True,
    ) -> str:
        """Reload a unit and wait for the job to finish."""
        return self._job_wait(
            "ReloadUnit", "reload", unit, mode, timeout_sec, raise_on_fail
        )

    def reload_or_restart_wait(
        self,
        unit: str,
        mode: str = "replace",
        *,
        timeout_sec: float | None = None,
        raise_on_fail: bool = True,
    ) -> str:
        """Reload or restart a unit and wait for the job to finish."""
        return self._job_wait(
            "ReloadOrRestartUnit", "restart", unit, mode, timeout_sec, raise_on_fail
        )

    # --------- Unit files / Listings ---------

    def enable(
        self, names: Iterable[str], *, runtime: bool = False, force: bool = True
    ) -> tuple[bool, list[InstallChange]]:
        """
        Enable unit files via Manager.EnableUnitFiles().

        Args:
            names: Iterable of unit file names.
            runtime: If True, only enable for the current runtime.
            force: If True, overwrite existing symlinks.

        Returns:
            Tuple (carries_install_info, changes) where carries_install_info
            indicates whether enablement carries install information and changes
            is the list of InstallChange objects.
        """
        carries, changes = self._unit_file_call(
            "EnableUnitFiles", names, runtime, force
        )
        return bool(carries), self._install_changes(changes)

    def disable(
        self, names: Iterable[str], *, runtime: bool = False
    ) -> list[InstallChange]:
        """Disable unit files via Manager.DisableUnitFiles()."""
        return self._install_changes(
            self._unit_file_call("DisableUnitFiles", names, runtime)
        )

    def mask(
        self, names: Iterable[str], *, runtime: bool = False, force: bool = True
    ) -> list[InstallChange]:
        """Mask unit files via Manager.MaskUnitFiles()."""
        return self._install_changes(
            self._unit_file_call("MaskUnitFiles", names, runtime, force)
        )

    def unmask(
        self, names: Iterable[str], *, runtime: bool = False
    ) -> list[InstallChange]:
        """Unmask unit files via Manager.UnmaskUnitFiles()."""
        return self._install_changes(
            self._unit_file_call("UnmaskUnitFiles", names, runtime)
        )

    def get_unit_file_state(self, file: str) -> str:
        """
        Return the unit file state for a given file name.

        Examples: 'enabled', 'disabled', 'masked', ...
        """
        try:
            return str(self._manager.GetUnitFileState(file))
        except DBusException as e:
            raise _map_dbus_error(e, f"GetUnitFileState({file})")

    def list_units(self) -> list[Unit]:
        """
        List all currently loaded units.

        Returns:
            List of Unit objects mirroring the fields returned by ListUnits().
        """
        try:
            rows = self._manager.ListUnits()
        except DBusException as e:
            raise _map_dbus_error(e, "ListUnits")

        out: list[Unit] = []
        for r in rows:
            out.append(
                Unit(
                    str(r[0]),
                    str(r[1]),
                    str(r[2]),
                    str(r[3]),
                    str(r[4]),
                    str(r[5]),
                    str(r[6]),
                    int(r[7]),
                    str(r[8]),
                    str(r[9]),
                )
            )
        return out

    def list_unit_files(self) -> list[UnitFile]:
        """
        List all unit files known to systemd.

        Returns:
            A list of UnitFile objects containing path and state for each unit.
        """
        try:
            rows = self._manager.ListUnitFiles()
        except DBusException as e:
            raise _map_dbus_error(e, "ListUnitFiles")

        return [UnitFile(path=str(r[0]), state=str(r[1])) for r in rows]

    def daemon_reload(self) -> None:
        """
        Trigger a systemd daemon reload (Manager.Reload()).
        """
        try:
            self._manager.Reload()
        except DBusException as e:
            raise _map_dbus_error(e, "Reload(daemon)")

    # --------- Signals ---------

    def subscribe(self) -> None:
        """
        Subscribe to systemd manager events.

        This is required for receiving property change and JobRemoved signals.
        """
        try:
            self._manager.Subscribe()
            self._signals_enabled = True
        except DBusException as e:
            raise _map_dbus_error(e, "Subscribe")

    def unsubscribe(self) -> None:
        """
        Unsubscribe from systemd manager events.
        """
        try:
            self._manager.Unsubscribe()
            self._signals_enabled = False
        except DBusException as e:
            raise _map_dbus_error(e, "Unsubscribe")

    def on_unit_properties_changed(
        self,
        unit: str,
        callback: Callable[[dict[str, Any]], None],
        *,
        only: Iterable[str] = ("ActiveState", "SubState"),
    ) -> Callable[[], None]:
        """
        Register a callback for unit property changes.

        Args:
            unit: Unit name, e.g. 'ssh.service'.
            callback: Callable receiving a dict of changed properties (already
                converted with _py()).
            only: Optional iterable of property names to filter for.

        Returns:
            A callable that, when invoked, unregisters the signal handler.
        """
        if not self._signals_enabled:
            self.subscribe()
        path = self._get_unit_path(unit)
        wanted = set(only or ())

        def _handler(
            interface: str, changed: dict[str, Any], invalidated: list[str]
        ) -> None:
            if interface != IFACE_UNIT:
                return
            payload = {
                k: _py(v) for k, v in changed.items() if not wanted or k in wanted
            }
            if payload:
                callback(payload)

        kwargs = dict(
            signal_name="PropertiesChanged", dbus_interface=IFACE_PROPS, path=path
        )
        self._bus.add_signal_receiver(_handler, **kwargs)
        self._signal_handlers.append((_handler, kwargs))

        def _off() -> None:
            try:
                self._bus.remove_signal_receiver(_handler, **kwargs)
            except Exception:
                pass

        return _off

    # --------- Regex matching across units ---------

    def match_units(
        self,
        patterns: Iterable[str],
        *,
        types: Iterable[str] = ("service", "socket", "timer"),
        flags: int = re.IGNORECASE,
        include_inactive_files: bool = True,
    ) -> list[UnitStatus]:
        """
        Find units whose names match any of the given regular expressions.

        The result merges runtime information from ListUnits() with install-time
        information from ListUnitFiles(). Unit files that are not loaded under
        their own name are reported as ``inactive``/``dead`` - except aliases
        (state ``alias``): ListUnits() only lists the alias target, so their
        runtime state is queried via the alias name, which systemd resolves to
        the target unit.

        Args:
            patterns: Sequence of Python regular expressions.
            types: Iterable of unit kinds to consider (e.g. {"service", "timer"}).
            flags: Regex flags passed to re.compile().
            include_inactive_files:
                If True, include unit files that are not currently loaded.

        Returns:
            A list of UnitStatus objects, sorted by unit name.
        """
        rx = [re.compile(p, flags) for p in patterns]
        type_set = set(types)

        # loaded units
        live = {
            u.name: u
            for u in self.list_units()
            if _kind_from_name(u.name) in type_set and any(r.search(u.name) for r in rx)
        }

        # unit files (install state), optional
        file_rows = self.list_unit_files() if include_inactive_files else []
        file_state_by_name: dict[str, str] = {}
        candidates_from_files: set[str] = set()
        for f in file_rows:
            name = _basename_or_name(f.path)
            if _kind_from_name(name) in type_set and any(r.search(name) for r in rx):
                candidates_from_files.add(name)
                file_state_by_name[name] = f.state

        # Union of live units and matching unit files.
        names = sorted(set(live.keys()) | candidates_from_files)

        out: list[UnitStatus] = []
        for name in names:
            file_state = (file_state_by_name.get(name) or "").lower() or None
            is_masked = file_state in MASKED_STATES
            is_enabled = (file_state in ENABLED_STATES) and not is_masked

            if name in live:
                u = live[name]
                out.append(
                    UnitStatus(
                        name=name,
                        kind=_kind_from_name(name),
                        description=u.description,
                        active_state=u.active_state,
                        sub_state=u.sub_state,
                        unit_file_state=file_state,
                        load_state=u.load_state,
                        is_enabled=is_enabled,
                        is_masked=is_masked,
                    )
                )
            elif file_state == "alias":
                runtime = self._alias_runtime(name)
                out.append(
                    UnitStatus(
                        name=name,
                        kind=_kind_from_name(name),
                        description=runtime.get("Description") or "",
                        active_state=runtime.get("ActiveState") or "inactive",
                        sub_state=runtime.get("SubState") or "dead",
                        unit_file_state=file_state,
                        load_state=runtime.get("LoadState"),
                        is_enabled=is_enabled,
                        is_masked=is_masked,
                    )
                )
            else:
                # unit file present, but not loaded
                out.append(
                    UnitStatus(
                        name=name,
                        kind=_kind_from_name(name),
                        description="",
                        active_state="inactive",
                        sub_state="dead",
                        unit_file_state=file_state,
                        load_state=None,
                        is_enabled=is_enabled,
                        is_masked=is_masked,
                    )
                )
        return out

    def _alias_runtime(self, name: str) -> dict[str, Any]:
        """
        Return Description/LoadState/ActiveState/SubState of an alias' target.

        Returns an empty dict if the alias cannot be resolved, so the caller
        falls back to "inactive"/"dead".
        """
        try:
            return self.get_unit_properties(
                name, keys=("Description", "LoadState", "ActiveState", "SubState")
            )
        except SystemdError:
            return {}

    # --------- Low-level helpers ---------

    def _get_unit_path(self, unit: str) -> str:
        """
        Resolve the D-Bus object path for a unit.

        The method first tries GetUnit() and falls back to LoadUnit() so that
        inactive/dead units can also be resolved.

        Raises:
            SystemdError: When the unit cannot be resolved.
        """
        try:
            return str(self._manager.GetUnit(unit))
        except DBusException as e1:
            try:
                return str(self._manager.LoadUnit(unit))
            except DBusException as e2:
                raise _map_dbus_error(e2, f"LoadUnit({unit})") from e1

    def _props_iface_for_unit(self, unit: str) -> Interface:
        """
        Return a cached Properties interface proxy for the given unit.

        The cache is keyed by unit name: a unit's object path is derived from
        its name and stable, so the GetUnit/LoadUnit round trip is only needed
        on first access.
        """
        props = self._unit_props_cache.get(unit)
        if props is None:
            obj = self._bus.get_object(SERVICE, self._get_unit_path(unit))
            props = Interface(obj, IFACE_PROPS)
            self._unit_props_cache[unit] = props

        return props

    def _get_unit_prop_str(self, unit: str, prop: str) -> str:
        """
        Helper to read a single unit property as string.

        Raises:
            UnitNotFoundError: If the unit does not exist.
        """
        props = self._props_iface_for_unit(unit)
        try:
            return str(props.Get(IFACE_UNIT, prop))
        except DBusException as e:
            raise _map_dbus_error(e, f"Get({unit},{prop})")

    def _job(self, method: str, unit: str, mode: str) -> str:
        """
        Call a lifecycle method of the manager (StartUnit, StopUnit, ...).

        Returns:
            The D-Bus job object path.

        Raises:
            SystemdError: Mapped from the D-Bus error.
        """
        try:
            return str(getattr(self._manager, method)(unit, mode))
        except DBusException as e:
            raise _map_dbus_error(e, f"{method}({unit})")

    def _job_wait(
        self,
        method: str,
        job_type: str,
        unit: str,
        mode: str,
        timeout_sec: float | None,
        raise_on_fail: bool,
    ) -> str:
        """Run a lifecycle method and wait for its job, see ``*_wait()``."""
        job = self._job(method, unit, mode)
        return self._wait_job_dispatch(
            job,
            unit=unit,
            job_type=job_type,
            timeout_sec=timeout_sec,
            raise_on_fail=raise_on_fail,
        )

    def _job_exists(self, job_path: str) -> bool:
        """Return True while the job object can still be read."""
        props = Interface(self._bus.get_object(SERVICE, job_path), IFACE_PROPS)
        try:
            props.Get(IFACE_JOB, "State")
            return True
        except DBusException as e:
            if _dbus_name(e) in JOB_GONE_ERRORS:
                return False
            raise _map_dbus_error(e, f"JobState({job_path})")

    def _unit_file_call(self, method: str, names: Iterable[str], *args: Any) -> Any:
        """
        Call a unit file method of the manager (EnableUnitFiles, ...).

        ``names`` is materialised once, so a generator works and still shows
        up in the error message.

        Raises:
            SystemdError: Mapped from the D-Bus error.
        """
        names = list(names)
        try:
            return getattr(self._manager, method)(names, *args)
        except DBusException as e:
            raise _map_dbus_error(e, f"{method}({','.join(names)})")

    @staticmethod
    def _install_changes(rows: Iterable[Any]) -> list[InstallChange]:
        """Convert the (type, file, destination) rows of a unit file call."""
        return [InstallChange(*map(str, row)) for row in rows]

    def _wait_job_dispatch(
        self,
        job_path: str,
        *,
        unit: str | None = None,
        job_type: str | None = None,
        timeout_sec: float | None,
        raise_on_fail: bool,
    ) -> str:
        """
        Dispatch job waiting to either the GLib or the polling implementation.

        This is used internally by the *_wait() lifecycle helpers.
        """
        wait = (
            self.wait_job
            if self._glib_enabled and GLib is not None
            else self.wait_job_poll
        )
        return wait(
            job_path,
            unit=unit,
            job_type=job_type,
            timeout_sec=timeout_sec,
            raise_on_fail=raise_on_fail,
        )
