"""Windows taskbar metadata for the native AgentChat window."""
from __future__ import annotations

import ctypes as ct
import subprocess
import sys
from pathlib import Path
from uuid import UUID

APP_ID = "AgentChat.Desktop"


class PropertyKey(ct.Structure):
    _fields_ = [("format", ct.c_ubyte * 16), ("id", ct.c_uint32)]


class StringProperty(ct.Structure):
    _fields_ = [
        ("type", ct.c_ushort), ("reserved", ct.c_ushort * 3),
        ("value", ct.c_wchar_p), ("padding", ct.c_void_p),
    ]


def set_taskbar_properties(hwnd: int, icon: Path, entrypoint: Path) -> None:
    """Set the icon and relaunch properties before assigning the taskbar identity."""
    shell = ct.WinDLL("shell32")
    ole = ct.OleDLL("ole32")
    get_store = shell.SHGetPropertyStoreForWindow
    get_store.argtypes = [ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_void_p)]
    get_store.restype = ct.HRESULT
    iid = (ct.c_ubyte * 16).from_buffer_copy(UUID("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99").bytes_le)
    property_set = (ct.c_ubyte * 16).from_buffer_copy(UUID("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3").bytes_le)
    store = ct.c_void_p()

    ole.CoInitialize(None)
    try:
        status = get_store(hwnd, ct.byref(iid), ct.byref(store))
        if status < 0:
            raise OSError(f"Windows returned HRESULT 0x{status & 0xffffffff:08x} for the taskbar property store")
        table = ct.cast(store, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
        release = ct.WINFUNCTYPE(ct.c_ulong, ct.c_void_p)(table[2])
        set_value = ct.WINFUNCTYPE(ct.HRESULT, ct.c_void_p, ct.POINTER(PropertyKey),
                                  ct.POINTER(StringProperty))(table[6])
        try:
            command = subprocess.list2cmdline([sys.executable, "-B", str(entrypoint)])
            properties = ((2, command), (3, f"{icon},0"), (4, "AgentChat"), (5, APP_ID))
            for prop_id, text in properties:
                key = PropertyKey(property_set, prop_id)
                value = StringProperty(31, value=text)
                status = set_value(store, ct.byref(key), ct.byref(value))
                if status < 0:
                    raise OSError(f"Windows rejected taskbar property {prop_id}: 0x{status & 0xffffffff:08x}")
        finally:
            release(store)
    finally:
        ole.CoUninitialize()
