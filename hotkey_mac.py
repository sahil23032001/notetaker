"""
System-wide shortcut using macOS's own hot-key service (the one apps like Alfred use).

Unlike watching every key press, this needs no Input Monitoring or Accessibility
permission, and it keeps working after the app is rebuilt.
"""

import ctypes
import time

_carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")

MODIFIERS = {"cmd": 0x0100, "shift": 0x0200, "alt": 0x0800, "ctrl": 0x1000}
EVENT_HOTKEY_EXISTS = -9878   # another app already uses this shortcut


def _fourcc(s):
    return int.from_bytes(s.encode("ascii"), "big")


class _EventTypeSpec(ctypes.Structure):
    _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]


class _EventHotKeyID(ctypes.Structure):
    _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]


_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)

_carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
_carbon.GetApplicationEventTarget.argtypes = []
_carbon.GetEventDispatcherTarget.restype = ctypes.c_void_p
_carbon.GetEventDispatcherTarget.argtypes = []
_carbon.InstallEventHandler.restype = ctypes.c_int32
_carbon.InstallEventHandler.argtypes = [ctypes.c_void_p, _HANDLER, ctypes.c_uint32,
                                        ctypes.POINTER(_EventTypeSpec), ctypes.c_void_p,
                                        ctypes.POINTER(ctypes.c_void_p)]
_carbon.RegisterEventHotKey.restype = ctypes.c_int32
_carbon.RegisterEventHotKey.argtypes = [ctypes.c_uint32, ctypes.c_uint32, _EventHotKeyID,
                                        ctypes.c_void_p, ctypes.c_uint32,
                                        ctypes.POINTER(ctypes.c_void_p)]
_carbon.UnregisterEventHotKey.restype = ctypes.c_int32
_carbon.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]


class CarbonHotkey:
    """Create and use on the main thread."""

    def __init__(self, callback):
        self._callback = callback
        self._last = 0.0
        self._ref = ctypes.c_void_p()
        self._registered = False

        def on_event(call_ref, event_ref, user_data):
            print("Shortcut pressed")
            if time.time() - self._last > 0.8:   # ignore accidental double presses / second channel
                self._last = time.time()
                try:
                    self._callback()
                except Exception as e:
                    print("Shortcut callback error:", e)
            return 0

        self._handler = _HANDLER(on_event)   # keep a reference so it isn't garbage-collected
        self._spec = _EventTypeSpec(_fourcc("keyb"), 5)   # kEventHotKeyPressed
        # Listen on both channels macOS may deliver shortcuts through in a Cocoa app.
        installed = 0
        for target in (_carbon.GetEventDispatcherTarget(), _carbon.GetApplicationEventTarget()):
            ref = ctypes.c_void_p()
            if _carbon.InstallEventHandler(target, self._handler, 1, ctypes.byref(self._spec),
                                           None, ctypes.byref(ref)) == 0:
                installed += 1
        if not installed:
            raise RuntimeError("could not install shortcut handler")

    def register(self, spec, keycodes):
        """spec like 'ctrl+alt+r'. Returns None on success, or a message saying why not."""
        self.unregister()
        parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
        mods = sum(MODIFIERS[p] for p in parts if p in MODIFIERS)
        keys = [p for p in parts if p not in MODIFIERS]
        if not keys or keys[0] not in keycodes:
            return "unknown key"
        hk_id = _EventHotKeyID(_fourcc("NTkr"), 1)
        err = _carbon.RegisterEventHotKey(keycodes[keys[0]], mods, hk_id,
                                          _carbon.GetEventDispatcherTarget(), 0,
                                          ctypes.byref(self._ref))
        if err == EVENT_HOTKEY_EXISTS:
            return "taken"
        if err != 0:
            return f"error {err}"
        self._registered = True
        return None

    def unregister(self):
        if self._registered:
            _carbon.UnregisterEventHotKey(self._ref)
            self._registered = False
