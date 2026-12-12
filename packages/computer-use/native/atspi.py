"""Pipelined requests and change events on the AT-SPI accessibility bus."""

from __future__ import annotations

import contextlib
import time
from typing import Any

from gi.repository import Gio, GLib

from common import BATCH, PROPERTIES, REGISTRY, STRUCTURE_EVENTS, Request

#: The accessibility bus launcher on the session bus.
A11Y_BUS = ("org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress")


class AtspiBus:
    """Pipelined AT-SPI requests and change events on the accessibility bus."""

    EVENTS = (
        "object:children-changed",
        "object:state-changed",
        "object:text-changed",
        "object:property-change",
        "object:selection-changed",
        "object:row-inserted",
        "object:row-deleted",
        "object:row-reordered",
        "object:model-changed",
        "object:visible-data-changed",
        "document:load-complete",
        "document:reload",
        "window:create",
        "window:destroy",
    )

    def __init__(self, addresses: list[str] | None = None) -> None:
        self.Gio = Gio
        self.GLib = GLib
        self.connection, self.address = self._connect(addresses or [])
        self.context = GLib.MainContext.default()
        self.activity: dict[str, float] = {}
        self.changes: dict[str, dict[str, Any]] = {}
        self.focused: dict[str, str] = {}
        self.last_event = 0.0
        self.subscriptions: list[int] = []
        self.listening = False
        self.pids: dict[str, int | None] = {}

    @staticmethod
    def _connect(addresses: list[str]) -> tuple[Gio.DBusConnection, str]:
        """Connect to the first reachable address; the launcher's is the last resort."""
        failure: Exception | None = None
        for candidate in [*addresses, ""]:
            opened = AtspiBus._open(candidate)
            if not isinstance(opened, Exception):
                return opened
            failure = opened
        raise failure or RuntimeError("No accessibility bus")

    @staticmethod
    def _open(candidate: str) -> tuple[Gio.DBusConnection, str] | Exception:
        """Connect to *candidate* (the launcher's address if empty), or the failure."""
        try:
            address = candidate or AtspiBus._launcher_address()
            connection = Gio.DBusConnection.new_for_address_sync(
                address,
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                None,
                None,
            )
        except Exception as exc:  # noqa: BLE001 -- a stale address: try the next
            return exc
        return connection, address

    @staticmethod
    def _launcher_address() -> str:
        """Return the address the session bus's accessibility launcher hands out."""
        session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        name, path, interface, method = A11Y_BUS
        return str(
            session.call_sync(
                name,
                path,
                interface,
                method,
                None,
                GLib.VariantType("(s)"),
                Gio.DBusCallFlags.NONE,
                2000,
                None,
            ).unpack()[0]
        )

    def _event(
        self,
        _connection: object,
        sender: str,
        path: str,
        _interface: str,
        member: str,
        parameters: GLib.Variant | None = None,
        *_: object,
    ) -> None:
        now = time.monotonic()
        self.activity[sender] = now
        self.last_event = now
        entry = self.changes.setdefault(sender, self._empty())
        if entry["overflow"]:
            return
        detail, value = "", 0
        if member == "StateChanged" and parameters is not None:
            with contextlib.suppress(Exception):
                detail, value = parameters.unpack()[:2]
        if member in {"LoadComplete", "Reload"}:
            entry["documents"].add(path)
        if detail == "focused" and value:
            self.focused[sender] = path
        if detail == "defunct" and value:
            # Chromium replaces objects (navigation, re-render) without
            # children-changed: re-read where the dead object used to be.
            entry["defunct"].add(path)
        elif detail == "busy" and not value:
            entry["structure"].add(path)  # a document finished loading
        kind = "structure" if member in STRUCTURE_EVENTS else "props"
        entry[kind].add(path)
        if len(entry["structure"]) + len(entry["props"]) > 4000:
            entry["overflow"] = True

    @staticmethod
    def _empty() -> dict[str, Any]:
        return {
            "structure": set(),
            "props": set(),
            "documents": set(),
            "defunct": set(),
            "overflow": False,
        }

    def take(self, bus: str) -> dict[str, Any]:
        """Return the changed object paths of one application since the previous take."""
        return self.changes.pop(bus, None) or self._empty()

    def listen(self) -> None:
        """Ask applications for change events while an execution runs."""
        if self.listening:
            return
        self.listening = True
        for interface in ("Object", "Document", "Window"):
            self.subscriptions.append(
                self.connection.signal_subscribe(
                    None,
                    f"org.a11y.atspi.Event.{interface}",
                    None,
                    None,
                    None,
                    self.Gio.DBusSignalFlags.NONE,
                    self._event,
                )
            )
        self.many(
            [
                Request(
                    REGISTRY,
                    "/org/a11y/atspi/registry",
                    REGISTRY,
                    "RegisterEvent",
                    (event, [], ""),
                    "(sass)",
                )
                for event in self.EVENTS
            ]
        )

    def unlisten(self) -> None:
        """Stop event delivery so idle applications do not emit for us."""
        if not self.listening:
            return
        self.listening = False
        self.many(
            [
                Request(
                    REGISTRY,
                    "/org/a11y/atspi/registry",
                    REGISTRY,
                    "DeregisterEvent",
                    (event,),
                    "(s)",
                )
                for event in self.EVENTS
            ]
        )
        for subscription in self.subscriptions:
            self.connection.signal_unsubscribe(subscription)
        self.subscriptions.clear()
        self.pump()

    def pump(self) -> None:
        """Deliver the events that arrived (without waiting for more)."""
        for _ in range(100000):
            if not self.context.pending():
                break
            self.context.iteration(may_block=False)

    def call(self, request: Request, timeout: int = 3000) -> tuple[Any, ...]:
        """Call one method and return its reply; failures raise."""
        bus, path, interface, method, args, signature = request
        variant = self.GLib.Variant(signature, args) if signature else None
        return self.connection.call_sync(
            bus,
            path,
            interface,
            method,
            variant,
            None,
            self.Gio.DBusCallFlags.NONE,
            timeout,
            None,
        ).unpack()

    def _get(self, bus: str, path: str, interface: str, name: str) -> tuple[Any, ...]:
        return self.call(
            Request(bus, path, PROPERTIES, "Get", (interface, name), "(ss)")
        )

    def get_int(self, bus: str, path: str, interface: str, name: str) -> int:
        """Return an integer property of an object."""
        return int(self._get(bus, path, interface, name)[0])

    def get_float(self, bus: str, path: str, interface: str, name: str) -> float:
        """Return a number property of an object."""
        return float(self._get(bus, path, interface, name)[0])

    def get_text(self, bus: str, path: str, interface: str, name: str) -> str:
        """Return a text property of an object."""
        return str(self._get(bus, path, interface, name)[0])

    def get_object(
        self, bus: str, path: str, interface: str, name: str
    ) -> tuple[str, str] | None:
        """Return an object reference property (bus name, object path); None if unset."""
        value = self._get(bus, path, interface, name)[0]
        return (str(value[0]), str(value[1])) if value else None

    def many(self, requests: list[Request], timeout: int = 3000) -> list[Any]:
        """Issue requests concurrently; failures are returned, not raised."""
        results: list[Any] = [None] * len(requests)
        for start in range(0, len(requests), BATCH):
            pending = [0]

            def done(
                connection: Gio.DBusConnection,
                result: Gio.AsyncResult,
                index: int,
                pending: list[int] = pending,
            ) -> None:
                try:
                    results[index] = connection.call_finish(result).unpack()
                except Exception as exc:  # noqa: BLE001 -- returned to the caller
                    results[index] = exc
                pending[0] -= 1

            for index in range(start, min(len(requests), start + BATCH)):
                bus, path, interface, method, args, signature = requests[index]
                variant = self.GLib.Variant(signature, args) if signature else None
                pending[0] += 1
                self.connection.call(
                    bus,
                    path,
                    interface,
                    method,
                    variant,
                    None,
                    self.Gio.DBusCallFlags.NONE,
                    timeout,
                    None,
                    done,
                    index,
                )
            deadline = time.monotonic() + timeout / 1000 + 2
            while pending[0] > 0 and time.monotonic() < deadline:
                self.context.iteration(may_block=True)
        return results

    def pid(self, bus: str) -> int | None:
        """Return the process ID of an application's bus connection, if the broker tells."""
        if bus not in self.pids:
            try:
                self.pids[bus] = int(
                    self.call(
                        Request(
                            "org.freedesktop.DBus",
                            "/org/freedesktop/DBus",
                            "org.freedesktop.DBus",
                            "GetConnectionUnixProcessID",
                            (bus,),
                            "(s)",
                        ),
                        1000,
                    )[0]
                )
            except Exception:  # noqa: BLE001 -- some brokers hide credentials
                self.pids[bus] = None
        return self.pids[bus]
