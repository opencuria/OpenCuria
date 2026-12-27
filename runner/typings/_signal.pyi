"""Types of CPython's signal implementation, as far as the guest programs use it.

They import it instead of ``signal``, whose enums cost a resident program a
megabyte.
"""

from collections.abc import Callable
from types import FrameType

SIGCHLD: int
SIGHUP: int
SIGINT: int
SIGKILL: int
SIGPIPE: int
SIGTERM: int
SIGXFSZ: int
SIG_DFL: int
SIG_IGN: int

def set_wakeup_fd(fd: int, /, *, warn_on_full_buffer: bool = ...) -> int: ...
def signal(
    signalnum: int, handler: Callable[[int, FrameType | None], object] | int, /
) -> object: ...
