from __future__ import annotations

import ast
import contextlib
import ctypes
import io
import unittest
from unittest.mock import call, patch

import pytest

from src.services.sessions.desktop import clipboard_selection

# The guest runs the helper with its system python3 (Ubuntu 20.04 ships 3.8);
# `from __future__ import annotations` sets the floor at Python 3.7.
_OLDEST_GUEST_PYTHON = (3, 7)
# Everything the helper imports at run time. Each name exists in the standard
# library of the oldest guest Python; newer typing names belong under
# `if TYPE_CHECKING:`.
_GUEST_RUNTIME_IMPORTS = {
    "__future__.annotations",
    "base64",
    "collections.abc.Sequence",
    "ctypes",
    "ctypes.util",
    "pathlib.Path",
    "shlex",
    "shutil",
    "subprocess",
    "sys",
    "threading",
    "time",
    "typing.TYPE_CHECKING",
}


class _PendingX11(ctypes.CDLL):
    """libX11 stand-in whose event queue always holds one prepared event."""

    def __init__(self, event: ctypes.Union) -> None:
        # No library is loaded: only the two calls below are used.
        self._prepared = event

    def XPending(self, display: object) -> int:  # noqa: N802 -- Xlib API name
        return 1

    def XNextEvent(self, display: object, destination: ctypes._CArgObject) -> None:  # noqa: N802 -- Xlib API name
        ctypes.memmove(
            destination, ctypes.byref(self._prepared), ctypes.sizeof(self._prepared)
        )


class _FakeXFixes:
    def __init__(self, owner=17, copied_owner=None):
        self.current_owner = owner
        self.copied_owner = copied_owner
        self.calls = []

    def owner(self):
        return self.current_owner

    def wait_for_owner(self, previous_owner, deadline):
        self.calls.append(("temporary-owner", previous_owner))
        self.current_owner = 23
        return 23

    def drain_events(self):
        self.calls.append(("drain", None))

    def wait_for_copy(self, deadline):
        self.calls.append(("copy-event", None))
        if self.copied_owner is None:
            raise clipboard_selection.ClipboardSelectionError
        self.current_owner = self.copied_owner
        return self.copied_owner

    def close(self):
        self.calls.append(("close", None))


class ClipboardSelectionHelperTests(unittest.TestCase):
    def test_wait_loop_accepts_real_xfixes_owner_notification(self):
        owner = 73
        event = clipboard_selection._XEvent()
        event.xfixes.type = 42
        event.xfixes.subtype = 0
        event.xfixes.owner = owner
        event.xfixes.selection = 11

        xfixes = object.__new__(clipboard_selection._XFixes)
        xfixes.display = object()
        xfixes._x11 = _PendingX11(event)
        xfixes._event_base = 42
        xfixes._selection = 11

        assert (
            xfixes._wait_for_selection_event(clipboard_selection.time.monotonic() + 1)
            == owner
        )

    def test_wait_loop_ignores_other_xfixes_subtypes(self):
        event = clipboard_selection._XEvent()
        event.xfixes.type = 42
        event.xfixes.subtype = 1
        event.xfixes.owner = 73
        event.xfixes.selection = 11

        xfixes = object.__new__(clipboard_selection._XFixes)
        xfixes.display = object()
        xfixes._x11 = _PendingX11(event)
        xfixes._event_base = 42
        xfixes._selection = 11
        with pytest.raises(clipboard_selection.ClipboardSelectionError):
            xfixes._wait_for_selection_event(clipboard_selection.time.monotonic())

    def test_guest_command_is_local_encoded_bounded_python_without_installs(self):
        command = clipboard_selection.build_guest_command(shift=True)
        assert "timeout --signal=TERM 2.5s python3 -c" in command
        assert command.endswith(" shift")
        assert "apt-get" not in command
        assert "base64.b64decode" in command

    def test_main_writes_unicode_without_extra_formatting(self):
        text = "same same — 日本語 🧪"
        output = io.StringIO()
        with (
            patch.object(clipboard_selection, "copy_selection", return_value=text),
            contextlib.redirect_stdout(output),
        ):
            result = clipboard_selection.main(["ctrl"])
        assert result == 0
        assert output.getvalue() == text

    def test_main_failure_is_generic_and_does_not_leak_old_clipboard(self):
        secret = "credential-that-must-not-appear"
        error = io.StringIO()
        with (
            patch.object(
                clipboard_selection,
                "copy_selection",
                side_effect=clipboard_selection.ClipboardSelectionError(secret),
            ),
            contextlib.redirect_stderr(error),
        ):
            result = clipboard_selection.main(["shift"])
        assert result == 1
        assert secret not in error.getvalue()
        assert error.getvalue() == "clipboard selection failed\n"

    def test_rich_image_clipboard_is_not_replaced_before_fresh_copy(self):
        xfixes = _FakeXFixes(owner=17, copied_owner=17)
        with (
            patch.object(clipboard_selection, "_XFixes", return_value=xfixes),
            patch.object(
                clipboard_selection,
                "_clipboard_targets",
                return_value={"TARGETS", "image/png"},
            ),
            patch.object(clipboard_selection, "_start_temporary_owner") as owner,
            patch.object(
                clipboard_selection, "_read_clipboard", return_value="not bytes"
            ) as read,
            patch.object(clipboard_selection, "_run_copy_key") as key,
        ):
            read.return_value = b"fresh image selection"
            result = clipboard_selection.copy_selection(shift=False)
        assert result == "fresh image selection"
        owner.assert_not_called()
        read.assert_called_once()
        key.assert_called_once()
        assert xfixes.current_owner == 17

    def test_rich_clipboard_noop_fails_without_temp_owner_or_plain_read(self):
        xfixes = _FakeXFixes(owner=17)
        with (
            patch.object(clipboard_selection, "_XFixes", return_value=xfixes),
            patch.object(
                clipboard_selection,
                "_clipboard_targets",
                return_value={"TARGETS", "image/png", "text/html"},
            ),
            patch.object(clipboard_selection, "_start_temporary_owner") as owner,
            patch.object(clipboard_selection, "_read_clipboard") as read,
            patch.object(clipboard_selection, "_run_copy_key") as key,
            pytest.raises(clipboard_selection.ClipboardSelectionError),
        ):
            clipboard_selection.copy_selection(shift=False)
        owner.assert_not_called()
        read.assert_not_called()
        key.assert_called_once()
        assert xfixes.current_owner == 17

    def test_noop_plain_text_uses_temp_owner_and_never_returns_snapshot(self):
        xfixes = _FakeXFixes(owner=17)
        with (
            patch.object(clipboard_selection, "_XFixes", return_value=xfixes),
            patch.object(
                clipboard_selection,
                "_clipboard_targets",
                return_value={"TARGETS", "UTF8_STRING", "STRING"},
            ),
            patch.object(
                clipboard_selection,
                "_read_previous_plain_text",
                return_value=b"old secret",
            ),
            patch.object(
                clipboard_selection, "_start_temporary_owner", return_value=object()
            ) as owner,
            patch.object(clipboard_selection, "_read_clipboard") as read,
            patch.object(clipboard_selection, "_run_copy_key") as key,
            pytest.raises(clipboard_selection.ClipboardSelectionError),
        ):
            clipboard_selection.copy_selection(shift=False)
        owner.assert_called_once()
        read.assert_not_called()
        key.assert_called_once()
        assert xfixes.current_owner == 23

    def test_repeated_same_text_is_returned_from_fresh_copy_operations(self):
        """Identical contents do not suppress the required ownership events."""
        xfixes = _FakeXFixes(owner=17, copied_owner=41)
        targets = {"TARGETS", "UTF8_STRING", "STRING"}
        with (
            patch.object(clipboard_selection, "_XFixes", return_value=xfixes),
            patch.object(
                clipboard_selection, "_clipboard_targets", return_value=targets
            ),
            patch.object(
                clipboard_selection, "_read_previous_plain_text", return_value=b"repeat"
            ),
            patch.object(
                clipboard_selection, "_start_temporary_owner", return_value=object()
            ) as owner,
            patch.object(
                clipboard_selection,
                "_read_clipboard",
                return_value=b"repeat",
            ) as read,
            patch.object(clipboard_selection, "_run_copy_key") as key,
        ):
            assert clipboard_selection.copy_selection(shift=False) == "repeat"
            xfixes.current_owner = 41
            assert clipboard_selection.copy_selection(shift=False) == "repeat"
        assert key.call_count == 2
        assert owner.call_count == 2
        assert read.call_count == 2
        assert all(call.kwargs["shift"] is False for call in key.call_args_list)

    def test_string_target_can_preserve_latin1_text_as_utf8(self):
        with patch.object(
            clipboard_selection,
            "_run_xclip_read",
            return_value=type("Result", (), {"returncode": 0, "stdout": b"caf\xe9"})(),
        ) as read:
            result = clipboard_selection._read_previous_plain_text({"STRING"}, 10.0)
        assert result == "café".encode()
        read.assert_has_calls(
            [
                call("UTF8_STRING", 10.0),
                call("STRING", 10.0),
            ]
        )


def _runtime_imports(source: str) -> set[str]:
    """Modules and names *source* imports when it runs (type-only imports excluded)."""
    imports: set[str] = set()
    pending: list[ast.AST] = [ast.parse(source)]
    while pending:
        node = pending.pop()
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == "TYPE_CHECKING"
        ):
            pending.extend(node.orelse)
            continue
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imports.update(f"{node.module}.{alias.name}" for alias in node.names)
        pending.extend(ast.iter_child_nodes(node))
    return imports


def test_guest_helper_parses_with_the_oldest_guest_python_grammar():
    ast.parse(clipboard_selection.guest_source(), feature_version=_OLDEST_GUEST_PYTHON)


def test_guest_helper_imports_only_what_the_oldest_guest_python_has():
    imports = _runtime_imports(clipboard_selection.guest_source())
    assert imports - _GUEST_RUNTIME_IMPORTS == set()


def test_type_only_imports_are_not_counted_as_runtime_imports():
    source = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n"
        "    from typing import TypeGuard\n"
        "else:\n"
        "    import json\n"
        "def f():\n"
        "    from typing import TypeGuard\n"
    )
    assert _runtime_imports(source) == {
        "typing.TYPE_CHECKING",
        "json",
        "typing.TypeGuard",
    }
