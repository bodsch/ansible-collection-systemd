# -*- coding: utf-8 -*-
# Unit tests for plugins/module_utils/systemd.py (SystemdClient).
#
# No real D-Bus connection is used: the bus, manager and object proxies are
# replaced by small fakes. dbus.Interface works on top of them because it only
# calls ``get_dbus_method(member, dbus_interface)`` on the wrapped object.

from __future__ import absolute_import, division, print_function

__metaclass__ = type

import pytest

dbus = pytest.importorskip("dbus")

from dbus.exceptions import DBusException  # noqa: E402

import ansible_collections.bodsch.systemd.plugins.module_utils.systemd as sd  # noqa: E402

UNKNOWN_OBJECT = "org.freedesktop.DBus.Error.UnknownObject"
IFACE_JOB = "org.freedesktop.systemd1.Job"


def _dbus_error(name, msg="error"):
    return DBusException(msg, name=name)


def _raising(exc):
    """Return a fake D-Bus method that raises ``exc`` whatever it is called with."""

    def _method(*args):
        raise exc

    return _method


class FakeObject:
    """Proxy stand-in: methods are looked up as (interface, member) or member."""

    def __init__(self, methods):
        self.methods = methods

    def get_dbus_method(self, member, dbus_interface=None):
        return self.methods.get((dbus_interface, member)) or self.methods[member]


class FakeBus:
    def __init__(self, objects=None):
        self.objects = objects or {}
        self.events = []
        self.closed = False

    def get_object(self, service, path):
        return self.objects[path]

    def add_signal_receiver(self, func, **kwargs):
        self.events.append(("add", kwargs.get("signal_name")))

    def remove_signal_receiver(self, func, **kwargs):
        if self.closed:
            raise RuntimeError("bus already closed")
        self.events.append(("remove", kwargs.get("signal_name")))

    def close(self):
        self.closed = True
        self.events.append(("close", None))


class FakeManager:
    def __init__(self, **methods):
        self.calls = []
        self._methods = methods

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def _call(*args):
            self.calls.append((name, args))
            impl = self._methods.get(name)
            if impl is None:
                raise AssertionError(f"unexpected manager call {name}{args}")
            return impl(*args)

        return _call


def make_client(bus=None, manager=None):
    client = sd.SystemdClient.__new__(sd.SystemdClient)
    client._bus = bus or FakeBus()
    client._manager = manager or FakeManager()
    client._glib_enabled = False
    client._signals_enabled = False
    client._signal_handlers = []
    client._unit_props_cache = {}
    return client


def unit_object(props):
    """
    Unit proxy whose Properties.Get returns values from ``props``.

    Like a real proxy, an unknown property raises a DBusException.
    """

    def _get(iface, key):
        if key not in props:
            raise _dbus_error("org.freedesktop.DBus.Error.InvalidArgs", key)
        return props[key]

    return FakeObject({"Get": _get})


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def test_interactive_authorization_maps_to_access_denied():
    err = sd._map_dbus_error(
        _dbus_error("org.freedesktop.DBus.Error.InteractiveAuthorizationRequired")
    )

    assert isinstance(err, sd.AccessDeniedError)


@pytest.mark.parametrize(
    "name,expected",
    [
        ("org.freedesktop.systemd1.NoSuchUnit", sd.UnitNotFoundError),
        (UNKNOWN_OBJECT, sd.UnitNotFoundError),
        ("org.freedesktop.DBus.Error.FileNotFound", sd.UnitNotFoundError),
        ("org.freedesktop.DBus.Error.AccessDenied", sd.AccessDeniedError),
        ("org.freedesktop.systemd1.JobFailed", sd.JobFailedError),
        ("org.freedesktop.DBus.Error.NoReply", sd.DBusIOError),
    ],
)
def test_map_dbus_error(name, expected):
    err = sd._map_dbus_error(_dbus_error(name, "boom"), "Ctx")

    assert type(err) is expected  # pylint: disable=unidiomatic-typecheck  # exact class on purpose
    assert str(err).startswith("Ctx: ")


def test_py_returns_plain_python_containers():
    # dbus.Array/dbus.Struct subclass list/tuple, so isinstance() would not
    # notice an unconverted value - the exact class has to be checked
    arr = sd._py(dbus.Array([dbus.String("x"), dbus.Int32(1)], signature="v"))
    struct = sd._py(dbus.Struct((dbus.String("x"), dbus.UInt32(2))))
    nested = sd._py(dbus.Dictionary({dbus.String("k"): dbus.Array([dbus.Boolean(1)])}))

    assert type(arr) is list and arr == ["x", 1]  # pylint: disable=unidiomatic-typecheck  # exact class on purpose
    assert type(struct) is tuple and struct == ("x", 2)  # pylint: disable=unidiomatic-typecheck  # exact class on purpose
    assert type(nested["k"]) is list and nested["k"] == [True]  # pylint: disable=unidiomatic-typecheck  # exact class on purpose


# ---------------------------------------------------------------------------
# connection handling
# ---------------------------------------------------------------------------


def test_client_uses_private_bus_connection(monkeypatch):
    calls = []
    bus = FakeBus({sd.MANAGER_PATH: FakeObject({})})

    def fake_system_bus(*args, **kwargs):
        calls.append(kwargs)
        return bus

    monkeypatch.setattr(sd.dbus, "SystemBus", fake_system_bus)

    sd.SystemdClient()

    assert calls == [{"private": True}]


def test_close_removes_signal_handlers_before_closing_the_bus():
    bus = FakeBus()
    client = make_client(bus=bus)
    client._signal_handlers.append((lambda *a: None, {"signal_name": "PropertiesChanged"}))

    client.close()
    client.close()  # idempotent

    assert bus.events == [("remove", "PropertiesChanged"), ("close", None)]


# ---------------------------------------------------------------------------
# unit lookups
# ---------------------------------------------------------------------------


def test_property_reads_resolve_the_unit_path_once():
    path = "/org/freedesktop/systemd1/unit/ssh_2eservice"
    manager = FakeManager(GetUnit=lambda unit: path)
    bus = FakeBus({path: unit_object({"ActiveState": "active", "SubState": "running"})})
    client = make_client(bus=bus, manager=manager)

    assert client.active_state("ssh.service") == "active"
    assert client.sub_state("ssh.service") == "running"
    client.get_unit_properties("ssh.service", keys=("ActiveState",))

    assert [c[0] for c in manager.calls] == ["GetUnit"]


def test_unit_path_falls_back_to_load_unit():
    manager = FakeManager(
        GetUnit=_raising(_dbus_error("org.freedesktop.systemd1.NoSuchUnit")),
        LoadUnit=lambda unit: "/unit/loaded",
    )
    client = make_client(manager=manager)

    assert client.ensure_loaded("idle.service") == "/unit/loaded"
    assert [c[0] for c in manager.calls] == ["GetUnit", "LoadUnit"]


def test_unit_file_error_message_names_units_from_generator():
    manager = FakeManager(
        EnableUnitFiles=_raising(
            _dbus_error("org.freedesktop.DBus.Error.AccessDenied", "denied")
        )
    )
    client = make_client(manager=manager)

    with pytest.raises(sd.AccessDeniedError) as exc:
        client.enable(n for n in ["a.timer", "b.timer"])

    assert "a.timer,b.timer" in str(exc.value)


def test_enable_returns_install_changes():
    manager = FakeManager(
        EnableUnitFiles=lambda names, runtime, force: (
            True,
            [("symlink", "/etc/x.wants/a.timer", "/lib/a.timer")],
        )
    )
    client = make_client(manager=manager)

    carries, changes = client.enable(["a.timer"])

    assert carries is True
    assert changes == [sd.InstallChange("symlink", "/etc/x.wants/a.timer", "/lib/a.timer")]
    assert manager.calls == [("EnableUnitFiles", (["a.timer"], False, True))]


# ---------------------------------------------------------------------------
# job waiting
# ---------------------------------------------------------------------------


def _gone(*args):
    raise _dbus_error(UNKNOWN_OBJECT, "job gone")


def _job_client(job_methods, unit_props):
    job_path = "/org/freedesktop/systemd1/job/42"
    unit_path = "/org/freedesktop/systemd1/unit/a_2eservice"
    manager = FakeManager(
        StartUnit=lambda unit, mode: job_path,
        GetUnit=lambda unit: unit_path,
    )
    bus = FakeBus({job_path: FakeObject(job_methods), unit_path: unit_object(unit_props)})
    return make_client(bus=bus, manager=manager), job_path


def test_start_wait_when_job_finished_before_it_could_be_inspected():
    # e.g. starting an already running unit: the job is gone immediately
    client, _unused = _job_client({"Get": _gone}, {"ActiveState": "active"})

    assert client.start_wait("a.service") == "done"


def test_wait_job_poll_detects_failed_start():
    client, _unused = _job_client({"Get": _gone}, {"ActiveState": "failed"})

    assert client.start_wait("a.service", raise_on_fail=False) == "failed"
    with pytest.raises(sd.JobFailedError):
        client.start_wait("a.service")


def test_wait_job_poll_zero_timeout_does_not_wait_forever():
    reads = {"n": 0}

    def job_get(iface, key):
        reads["n"] += 1
        if reads["n"] > 500:  # safety net so a regression fails instead of hanging
            _gone()
        return {"JobType": "start", "Unit": ("a.service", "/u"), "State": "running"}[key]

    client, job_path = _job_client({"Get": job_get}, {"ActiveState": "active"})

    result = client.wait_job_poll(
        job_path, timeout_sec=0, raise_on_fail=False, poll_interval=0
    )

    assert result == "timeout-wait"


class _NeverRunLoop:
    def __init__(self):
        pass

    def run(self):
        raise AssertionError("GLib main loop would block forever")

    def quit(self):
        pass


class _FakeGLib:
    MainLoop = _NeverRunLoop

    @staticmethod
    def timeout_add(ms, cb):
        pass


def test_wait_job_glib_does_not_hang_when_job_already_finished(monkeypatch):
    monkeypatch.setattr(sd, "GLib", _FakeGLib)
    client, _unused = _job_client({"Get": _gone}, {"ActiveState": "active"})
    client._glib_enabled = True
    client._signals_enabled = True  # skip Subscribe()

    assert client.start_wait("a.service") == "done"


# ---------------------------------------------------------------------------
# match_units
# ---------------------------------------------------------------------------


def _list_units_row(name, active, sub, description=""):
    return (name, description, "loaded", active, sub, "", f"/unit/{name}", 0, "", "/")


def _match_client():
    broker_path = "/org/freedesktop/systemd1/unit/dbus_2dbroker_2eservice"
    manager = FakeManager(
        ListUnits=lambda: [
            _list_units_row("dbus-broker.service", "active", "running", "D-Bus Broker")
        ],
        ListUnitFiles=lambda: [
            ("/usr/lib/systemd/system/dbus-broker.service", "disabled"),
            ("/usr/lib/systemd/system/dbus.service", "alias"),
            ("/usr/lib/systemd/system/dbus-idle.service", "disabled"),
        ],
        # GetUnit on an alias resolves to the target unit object
        GetUnit=lambda unit: broker_path,
    )
    bus = FakeBus(
        {
            broker_path: unit_object(
                {
                    "Description": "D-Bus Broker",
                    "LoadState": "loaded",
                    "ActiveState": "active",
                    "SubState": "running",
                }
            )
        }
    )
    return make_client(bus=bus, manager=manager), manager


def test_match_units_reports_runtime_state_of_aliases():
    client, _unused = _match_client()

    units = {u.name: u for u in client.match_units([r"^dbus\.service$"])}

    alias = units["dbus.service"]
    assert (alias.active_state, alias.sub_state) == ("active", "running")
    assert alias.load_state == "loaded"
    assert alias.description == "D-Bus Broker"
    assert alias.unit_file_state == "alias" and alias.is_enabled


def test_match_units_unloaded_unit_file_stays_inactive_without_extra_calls():
    client, manager = _match_client()

    units = {u.name: u for u in client.match_units([r"^dbus-idle"])}

    idle = units["dbus-idle.service"]
    assert (idle.active_state, idle.sub_state, idle.load_state) == ("inactive", "dead", None)
    assert [c[0] for c in manager.calls] == ["ListUnits", "ListUnitFiles"]


def test_match_units_merges_loaded_units_and_unit_files():
    client, _unused = _match_client()

    names = [u.name for u in client.match_units([r"^dbus"])]

    assert names == ["dbus-broker.service", "dbus-idle.service", "dbus.service"]


# ---------------------------------------------------------------------------
# user manager bus address
# ---------------------------------------------------------------------------


@pytest.fixture
def bus_factories(monkeypatch):
    """Record which dbus connection factory the client uses."""
    calls = []
    bus = FakeBus({sd.MANAGER_PATH: FakeObject({})})

    def session_bus(*args, **kwargs):
        calls.append(("SessionBus", kwargs))
        return bus

    def bus_connection(address, *args, **kwargs):
        calls.append(("BusConnection", address))
        return bus

    monkeypatch.setattr(sd.dbus, "SessionBus", session_bus)
    monkeypatch.setattr(sd.dbus.bus, "BusConnection", bus_connection)
    return calls


def test_user_manager_uses_session_bus_address_from_environment(monkeypatch, bus_factories):
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")

    sd.SystemdClient(user_manager=True)

    assert bus_factories == [("SessionBus", {"private": True})]


def test_user_manager_falls_back_to_xdg_runtime_dir(monkeypatch, tmp_path, bus_factories):
    (tmp_path / "bus").touch()
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    sd.SystemdClient(user_manager=True)

    assert bus_factories == [("BusConnection", f"unix:path={tmp_path}/bus")]


def test_user_manager_falls_back_to_run_user_uid(monkeypatch, bus_factories):
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(sd.os, "geteuid", lambda: 4711)
    monkeypatch.setattr(sd.os.path, "exists", lambda p: p == "/run/user/4711/bus")

    sd.SystemdClient(user_manager=True)

    assert bus_factories == [("BusConnection", "unix:path=/run/user/4711/bus")]


def test_user_manager_without_bus_raises_helpful_error(monkeypatch, tmp_path, bus_factories):
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))  # no "bus" socket inside

    with pytest.raises(sd.SystemdError) as exc:
        sd.SystemdClient(user_manager=True)

    assert f"{tmp_path}/bus" in str(exc.value)
    assert "become_user" in str(exc.value)
    assert bus_factories == []


# ---------------------------------------------------------------------------
# without python3-dbus
# ---------------------------------------------------------------------------


def _load_without_dbus(monkeypatch):
    """Load a private copy of systemd.py while 'dbus' cannot be imported."""
    import importlib.util
    import sys

    for name in ("dbus", "dbus.bus", "dbus.exceptions", "dbus.mainloop", "dbus.mainloop.glib"):
        monkeypatch.setitem(sys.modules, name, None)

    spec = importlib.util.spec_from_file_location("systemd_without_dbus", sd.__file__)
    module = importlib.util.module_from_spec(spec)
    # dataclasses look the defining module up in sys.modules
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


def test_module_imports_without_dbus(monkeypatch):
    nodbus = _load_without_dbus(monkeypatch)

    assert nodbus.HAS_DBUS is False
    assert nodbus.DBUS_IMPORT_ERROR


def test_client_without_dbus_raises_systemd_error(monkeypatch):
    nodbus = _load_without_dbus(monkeypatch)

    with pytest.raises(nodbus.SystemdError) as exc:
        nodbus.SystemdClient()

    assert "python3-dbus" in str(exc.value)
