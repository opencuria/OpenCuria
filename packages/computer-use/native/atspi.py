"""Pipelined requests and change events on the AT-SPI accessibility bus."""

from __future__ import annotations

import contextlib
import time
from typing import Any

from common import BATCH, PROPERTIES, REGISTRY, STRUCTURE_EVENTS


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
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib

        self.Gio = Gio
        self.GLib = GLib
        self.connection = None
        candidates = list(addresses or [])
        candidates.append("")  # last resort: the session bus launcher
        failure: Exception | None = None
        for address in candidates:
            try:
                if not address:
                    session = Gio.bus_get_sync(Gio.BusType.SESSION, None)
                    address = session.call_sync(
                        "org.a11y.Bus",
                        "/org/a11y/bus",
                        "org.a11y.Bus",
                        "GetAddress",
                        None,
                        GLib.VariantType("(s)"),
                        Gio.DBusCallFlags.NONE,
                        2000,
                        None,
                    ).unpack()[0]
                self.connection = Gio.DBusConnection.new_for_address_sync(
                    address,
                    Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                    | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                    None,
                    None,
                )
                self.address = address
                break
            except Exception as exc:  # noqa: BLE001 -- a stale address: try the next
                failure = exc
        if self.connection is None:
            raise failure or RuntimeError("No accessibility bus")
        self.context = GLib.MainContext.default()
        self.activity: dict[str, float] = {}
        self.changes: dict[str, dict[str, Any]] = {}
        self.focused: dict[str, str] = {}
        self.last_event = 0.0
        self.subscriptions: list[int] = []
        self.listening = False
        self.pids: dict[str, int | None] = {}

    def _event(
        self,
        _connection: Any,
        sender: str,
        path: str,
        _interface: str,
        member: str,
        parameters: Any = None,
        *_: Any,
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
        """Changed object paths of one application since the previous take."""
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
                (
                    REGISTRY,
                    "/org/a11y/atspi/registry",
                    REGISTRY,
                    "RegisterEvent",
                    (event, [], ""),
                    "(sass)",
                )
                for event in self.EVENTS
            ]  # fmt: skip
        )

    def unlisten(self) -> None:
        """Stop event delivery so idle applications do not emit for us."""
        if not self.listening:
            return
        self.listening = False
        self.many(
            [
                (
                    REGISTRY,
                    "/org/a11y/atspi/registry",
                    REGISTRY,
                    "DeregisterEvent",
                    (event,),
                    "(s)",
                )
                for event in self.EVENTS
            ]  # fmt: skip
        )
        for subscription in self.subscriptions:
            self.connection.signal_unsubscribe(subscription)
        self.subscriptions.clear()
        self.pump()

    def pump(self) -> None:
        for _ in range(100000):
            if not self.context.pending():
                break
            self.context.iteration(False)

    def call(
        self,
        bus: str,
        path: str,
        interface: str,
        method: str,
        args: Any = None,
        signature: str | None = None,
        timeout: int = 3000,
    ) -> tuple:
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

    def get(self, bus: str, path: str, interface: str, name: str) -> Any:
        return self.call(bus, path, PROPERTIES, "Get", (interface, name), "(ss)")[0]

    def many(self, requests: list[tuple], timeout: int = 3000) -> list[Any]:
        """Issue requests concurrently; failures are returned, not raised."""
        results: list[Any] = [None] * len(requests)
        for start in range(0, len(requests), BATCH):
            pending = [0]

            def done(
                connection: Any, result: Any, index: int, pending: list[int] = pending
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
                self.context.iteration(True)
        return results

    def pid(self, bus: str) -> int | None:
        if bus not in self.pids:
            try:
                self.pids[bus] = int(
                    self.call(
                        "org.freedesktop.DBus",
                        "/org/freedesktop/DBus",
                        "org.freedesktop.DBus",
                        "GetConnectionUnixProcessID",
                        (bus,),
                        "(s)",
                        1000,
                    )[0]
                )
            except Exception:  # noqa: BLE001 -- some brokers hide credentials
                self.pids[bus] = None
        return self.pids[bus]
