"""Platform abstraction seam.

All OS-specific behavior lives in exactly one of two sibling backends:

    _posix.py    Linux/macOS
    _windows.py  Windows

Neither backend imports the other, and nothing outside this package
branches on the platform. `grep -rn "sys.platform" src/` should return
hits only inside this package.

Both backends must import cleanly on both platforms — the contract test
in tests/test_platform_compat.py loads both regardless of host OS, and
that is what keeps them from drifting apart while each is maintained
separately.
"""
from __future__ import annotations

import sys

if sys.platform == "win32":
    from . import _windows as _backend
else:
    from . import _posix as _backend

spawn_kwargs = _backend.spawn_kwargs
no_window_kwargs = _backend.no_window_kwargs
kill_process_tree = _backend.kill_process_tree
reap_children = _backend.reap_children
read_rss_bytes = _backend.read_rss_bytes
boot_time = _backend.boot_time
install_stop_handlers = _backend.install_stop_handlers
service_start = _backend.service_start
service_stop = _backend.service_stop
service_status = _backend.service_status
service_logs = _backend.service_logs
terminal_supported = _backend.terminal_supported
spawn_terminal = _backend.spawn_terminal

__all__ = [
    "spawn_kwargs",
    "no_window_kwargs",
    "kill_process_tree",
    "reap_children",
    "read_rss_bytes",
    "boot_time",
    "install_stop_handlers",
    "service_start",
    "service_stop",
    "service_status",
    "service_logs",
    "terminal_supported",
    "spawn_terminal",
]
