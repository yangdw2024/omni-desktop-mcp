"""Platform desktop backends."""

from __future__ import annotations

import sys

from omni_desktop_mcp.backends.base import DesktopBackend


def create_backend() -> DesktopBackend:
    if sys.platform == "win32":
        from omni_desktop_mcp.backends.windows import WindowsDesktopBackend

        return WindowsDesktopBackend()
    if sys.platform == "darwin":
        from omni_desktop_mcp.backends.macos import MacOSDesktopBackend

        return MacOSDesktopBackend()
    from omni_desktop_mcp.backends.linux import LinuxDesktopBackend

    return LinuxDesktopBackend()
