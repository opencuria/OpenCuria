"""Gio: D-Bus connections and the desktop's application entries."""

from collections.abc import Callable
from enum import IntFlag

from gi.repository import GLib

class BusType(IntFlag):
    SESSION = 2

class DBusCallFlags(IntFlag):
    NONE = 0

class DBusConnectionFlags(IntFlag):
    AUTHENTICATION_CLIENT = 1
    MESSAGE_BUS_CONNECTION = 4

class DBusSignalFlags(IntFlag):
    NONE = 0

class AsyncResult: ...
class Cancellable: ...
class DBusAuthObserver: ...

class DBusConnection:
    @staticmethod
    def new_for_address_sync(
        address: str,
        flags: DBusConnectionFlags,
        observer: DBusAuthObserver | None,
        cancellable: Cancellable | None,
    ) -> DBusConnection: ...
    def call_sync(
        self,
        bus_name: str | None,
        object_path: str,
        interface_name: str,
        method_name: str,
        parameters: GLib.Variant | None,
        reply_type: GLib.VariantType | None,
        flags: DBusCallFlags,
        timeout_msec: int,
        cancellable: Cancellable | None,
    ) -> GLib.Variant: ...
    # The driver's batched calls: no reply type check, no cancellation.
    def call(
        self,
        bus_name: str | None,
        object_path: str,
        interface_name: str,
        method_name: str,
        parameters: GLib.Variant | None,
        reply_type: None,
        flags: DBusCallFlags,
        timeout_msec: int,
        cancellable: None,
        callback: Callable[[DBusConnection, AsyncResult, int], None],
        user_data: int,
    ) -> None: ...
    def call_finish(self, res: AsyncResult) -> GLib.Variant: ...
    def signal_subscribe(
        self,
        sender: str | None,
        interface_name: str | None,
        member: str | None,
        object_path: str | None,
        arg0: str | None,
        flags: DBusSignalFlags,
        callback: Callable[
            [DBusConnection, str, str, str, str, GLib.Variant | None], None
        ],
    ) -> int: ...
    def signal_unsubscribe(self, subscription_id: int) -> None: ...

def bus_get_sync(
    bus_type: BusType, cancellable: Cancellable | None
) -> DBusConnection: ...

class AppLaunchContext: ...

class DesktopAppInfo:
    # Gio.AppInfo is an interface; on Linux every entry is a DesktopAppInfo.
    @staticmethod
    def new(desktop_id: str) -> DesktopAppInfo | None: ...
    @staticmethod
    def new_from_filename(filename: str) -> DesktopAppInfo | None: ...
    def get_boolean(self, key: str) -> bool: ...
    def get_commandline(self) -> str | None: ...
    def get_id(self) -> str | None: ...
    def get_is_hidden(self) -> bool: ...
    def get_name(self) -> str: ...
    def get_nodisplay(self) -> bool: ...
    def get_startup_wm_class(self) -> str | None: ...
    def launch(self, files: list[str], context: AppLaunchContext | None) -> bool: ...

class AppInfo:
    @staticmethod
    def get_all() -> list[DesktopAppInfo]: ...
