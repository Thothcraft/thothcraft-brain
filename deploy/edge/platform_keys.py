#!/usr/bin/env python3
"""Cross-platform evdev -> native key translation for the remote-desktop input wire.

`server/remote_desktop.py` defines a platform-neutral Input protocol: agent and
viewer commands carry Linux evdev codes (the same numbering desktop.py emits and
the desktop.task prompt documents). Each per-OS host bridge translates those
codes into whatever the native injector expects:

  linux   -> X keysyms, via org.gnome.Mutter.RemoteDesktop NotifyKeyboardKeysym
             (what thoth-vnc's /input "key" op accepts); also works with
             XTest/UInput-based hosts.
  macos   -> CoreGraphics CGKeyCode (kVK_*), for a Quartz CGEventPost host.
  windows -> Win32 virtual-key codes (VK_*), for a SendInput host.

A host bridge picks its row with `table_for(platform)` and looks up
`table[evdev_code]`; unknown codes must be dropped by the caller, never
re-emitted, so a task written for one OS can never inject garbage on another.
"""

# Shared evdev numbering (the wire format). Codes follow
# https://github.com/torvalds/linux/blob/master/include/uapi/linux/input-event-codes.h
EVDEV_ROWS = [("1234567890-=", 2), ("qwertyuiop[]", 16),
              ("asdfghjkl;'`", 30), ("zxcvbnm,./", 44)]
EVDEV_EXTRA = {"\\": 43, " ": 57}
EVDEV_NAMED = {  # key functions that matter for agent control
    "esc": 1, "backspace": 14, "tab": 15, "enter": 28, "ctrl_l": 29,
    "shift_l": 42, "alt_l": 56, "caps": 58, "enter_kp": 96, "ctrl_r": 97,
    "alt_r": 100, "home": 102, "up": 103, "pageup": 104, "left": 105,
    "right": 106, "end": 107, "down": 108, "pagedown": 109, "insert": 110,
    "delete": 111, "super_l": 125, "super_r": 126, "menu": 127,
}
EVDEV_FN = {f"f{i + 1}": 59 + i for i in range(10)} | {"f11": 87, "f12": 88}
BUTTONS = {"left": 272, "right": 273, "middle": 274}  # evdev -> semantic name


def _char_codes():
    out = {}
    for chars, start in EVDEV_ROWS:
        for code, ch in enumerate(chars, start):
            out[code] = ch
    for ch, code in EVDEV_EXTRA.items():
        out[code] = ch
    return out


_CHARS = _char_codes()

# ---------------------------------------------------------------- linux/X11 --
# X keysyms: printable Latin-1 maps 1:1 to the codepoint; named keys use the
# X11 keysymdef values.
LINUX = {code: ord(ch) for code, ch in _CHARS.items()}
LINUX.update({
    1: 0xFF1B, 14: 0xFF08, 15: 0xFF09, 28: 0xFF0D, 29: 0xFFE3, 42: 0xFFE1,
    54: 0xFFE2, 56: 0xFFE9, 57: 0x20, 58: 0xFFE5, 96: 0xFF8D, 97: 0xFFE4,
    100: 0xFFEA, 102: 0xFF50, 103: 0xFF52, 104: 0xFF55, 105: 0xFF51,
    106: 0xFF53, 107: 0xFF4F, 108: 0xFF54, 109: 0xFF56, 110: 0xFF63,
    111: 0xFFFF, 125: 0xFFEB, 126: 0xFFEC, 127: 0xFF67,
})
for _i in range(10):
    LINUX[59 + _i] = 0xFFBE + _i  # F1-F10
LINUX[87], LINUX[88] = 0xFFC8, 0xFFC9  # F11, F12
LINUX_BUTTONS = {272: 272, 273: 273, 274: 274}  # mutter takes evdev buttons

# ------------------------------------------------------------------ macOS ---
# CGKeyCode values, ANSI layout (keycodes.h / Events.h kVK_*).
_MACOS_CHARS = {
    "0": 0x1D, "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "5": 0x17,
    "6": 0x16, "7": 0x1A, "8": 0x1C, "9": 0x19, "-": 0x1B, "=": 0x18,
    "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "t": 0x11, "y": 0x10,
    "u": 0x20, "i": 0x22, "o": 0x1F, "p": 0x23, "[": 0x21, "]": 0x1E,
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "g": 0x05, "h": 0x04,
    "j": 0x26, "k": 0x28, "l": 0x25, ";": 0x29, "'": 0x27, "`": 0x32,
    "z": 0x06, "x": 0x07, "c": 0x08, "v": 0x09, "b": 0x0B, "n": 0x2D,
    "m": 0x2E, ",": 0x2B, ".": 0x2F, "/": 0x2C, "\\": 0x2A, " ": 0x31,
}
MACOS = {code: _MACOS_CHARS[ch] for code, ch in _CHARS.items() if ch in _MACOS_CHARS}
MACOS.update({
    1: 0x35, 14: 0x33, 15: 0x30, 28: 0x24, 29: 0x3B, 42: 0x38,
    54: 0x3C, 56: 0x3A, 58: 0x39, 96: 0x4C, 97: 0x3E, 100: 0x3D,
    102: 0x73, 103: 0x7E, 104: 0x74, 105: 0x7B, 106: 0x7C, 107: 0x77,
    108: 0x7D, 109: 0x79, 110: 0x72, 111: 0x75, 125: 0x37, 126: 0x36,
})
for _i, _k in enumerate((0x7A, 0x78, 0x63, 0x76, 0x60, 0x61, 0x62, 0x64,
                        0x65, 0x6D)):
    MACOS[59 + _i] = _k  # F1-F10
MACOS[87], MACOS[88] = 0x67, 0x6F  # F11, F12
MACOS_BUTTONS = {272: "left", 273: "right", 274: "middle"}

# ---------------------------------------------------------------- Windows ---
# Win32 VK_* values, US layout.
_WIN_CHARS = {ch: ord(ch.upper()) for ch in _CHARS.values() if ch.isalnum() or
              ch == " "}
_WIN_CHARS.update({"-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA,
                   "'": 0xDE, "`": 0xC0, "\\": 0xDC, ",": 0xBC, ".": 0xBE,
                   "/": 0xBF})
WINDOWS = {code: _WIN_CHARS[ch] for code, ch in _CHARS.items()}
WINDOWS.update({
    1: 0x1B, 14: 0x08, 15: 0x09, 28: 0x0D, 29: 0xA2, 42: 0xA0,
    54: 0xA1, 56: 0xA4, 58: 0x14, 96: 0x0D, 97: 0xA3, 100: 0xA5,
    102: 0x24, 103: 0x26, 104: 0x21, 105: 0x25, 106: 0x27, 107: 0x23,
    108: 0x28, 109: 0x22, 110: 0x2D, 111: 0x2E, 125: 0x5B, 126: 0x5C,
    127: 0x5D,
})
for _i in range(10):
    WINDOWS[59 + _i] = 0x70 + _i  # VK_F1..VK_F10
WINDOWS[87], WINDOWS[88] = 0x7A, 0x7B  # F11, F12
WINDOWS_BUTTONS = {272: "left", 273: "right", 274: "middle"}

TABLES = {"linux": LINUX, "macos": MACOS, "darwin": MACOS,
          "windows": WINDOWS, "win32": WINDOWS}
BUTTON_TABLES = {"linux": LINUX_BUTTONS, "macos": MACOS_BUTTONS,
                 "darwin": MACOS_BUTTONS, "windows": WINDOWS_BUTTONS,
                 "win32": WINDOWS_BUTTONS}


def table_for(platform):
    """Native key table for a host platform name; default linux."""
    return TABLES[(platform or "linux").lower()]


def buttons_for(platform):
    return BUTTON_TABLES[(platform or "linux").lower()]
