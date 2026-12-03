"""python-socketio exceptions.

The backend catches ``TimeoutError`` and raises ``ConnectionRefusedError``;
every exception the library defines is a ``SocketIOError`` subclass. Module
``__getattr__`` names them without shadowing the builtins of the same name.
"""

class SocketIOError(Exception): ...

def __getattr__(name: str) -> type[SocketIOError]: ...
