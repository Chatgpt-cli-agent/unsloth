"""Press one shortcut on a wlroots-style compositor, with a complete keymap.

Usage: virtual-keyboard.py LAYOUT VARIANT OPTIONS MODS KEY
MODS is a comma-separated list of ctrl, alt, shift and super. KEY is a keysym
name such as Return, s or F5.

wtype sends a keymap with only the keys it types. An input method that passes
it on leaves the compositor without the others, so it can't look up a shortcut
until somebody touches a real keyboard. Node can't send the file descriptor
that a keymap needs, so this is Python. It only uses the standard library and
libxkbcommon, which every such compositor already loads.
"""

import array
import ctypes
import os
import socket
import struct
import sys
import time

SEAT, MANAGER = "wl_seat", "zwp_virtual_keyboard_manager_v1"
MODIFIERS = {"shift": 1, "ctrl": 4, "alt": 8, "super": 64}


class Names(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_char_p)
        for name in ("rules", "model", "layout", "variant", "options")
    ]


def keymap(layout, variant, options, key):
    """The keymap as text, and where KEY is on it: (code, needs shift)."""
    xkb = ctypes.CDLL("libxkbcommon.so.0")
    pointer, uint = ctypes.c_void_p, ctypes.c_uint32
    for name, result, *arguments in (
        ("xkb_context_new", pointer, ctypes.c_int),
        ("xkb_keymap_new_from_names", pointer, pointer, pointer, ctypes.c_int),
        ("xkb_keymap_get_as_string", pointer, pointer, ctypes.c_int),
        ("xkb_keysym_from_name", uint, ctypes.c_char_p, ctypes.c_int),
        ("xkb_keymap_min_keycode", uint, pointer),
        ("xkb_keymap_max_keycode", uint, pointer),
        (
            "xkb_keymap_key_get_syms_by_level",
            ctypes.c_int,
            pointer,
            uint,
            uint,
            uint,
            ctypes.POINTER(ctypes.POINTER(uint)),
        ),
    ):
        function = getattr(xkb, name)
        function.restype, function.argtypes = result, arguments
    context = xkb.xkb_context_new(0)
    names = Names(None, None, layout.encode(), variant.encode(), options.encode())
    compiled = xkb.xkb_keymap_new_from_names(context, ctypes.byref(names), 0)
    if not compiled:
        raise SystemExit("The keyboard layout could not be read.")
    wanted = xkb.xkb_keysym_from_name(key.encode(), 0)
    symbols = ctypes.POINTER(uint)()
    if wanted:
        for level in (0, 1):
            for code in range(
                xkb.xkb_keymap_min_keycode(compiled),
                xkb.xkb_keymap_max_keycode(compiled) + 1,
            ):
                count = xkb.xkb_keymap_key_get_syms_by_level(
                    compiled, code, 0, level, ctypes.byref(symbols)
                )
                if count == 1 and symbols[0] == wanted:
                    text = ctypes.string_at(xkb.xkb_keymap_get_as_string(compiled, 1))
                    return text, code, level == 1
    raise SystemExit("That key is not on the keyboard layout.")


class Wayland:
    def __init__(self):
        name = os.environ.get("WAYLAND_DISPLAY") or "wayland-0"
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(2)
        self.socket.connect(os.path.join(os.environ.get("XDG_RUNTIME_DIR", ""), name))
        self.next, self.pending, self.globals = 2, b"", {}

    def new(self):
        self.next += 1
        return self.next - 1

    def send(self, target, opcode, body=b"", fd=None):
        data = struct.pack("=IHH", target, opcode, 8 + len(body)) + body
        control = (
            []
            if fd is None
            else [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [fd]))]
        )
        sent = self.socket.sendmsg([data], control)
        self.socket.sendall(data[sent:])

    def sync(self):
        callback = self.new()
        self.send(1, 0, struct.pack("=I", callback))
        while True:
            while len(self.pending) < 8:
                self.read()
            target, opcode, size = struct.unpack_from("=IHH", self.pending)
            while len(self.pending) < size:
                self.read()
            body, self.pending = self.pending[8:size], self.pending[size:]
            if target == 1 and opcode == 0:
                raise SystemExit("The compositor refused the virtual keyboard.")
            if target == 2 and opcode == 0:
                number, length = struct.unpack_from("=II", body)
                self.globals.setdefault(body[8 : 7 + length].decode(), number)
            if target == callback:
                return

    def read(self):
        data = self.socket.recv(65536)
        if not data:
            raise SystemExit("The compositor closed the connection.")
        self.pending += data

    def bind(self, name):
        if name not in self.globals:
            raise SystemExit("This compositor has no virtual keyboard.")
        text = name.encode() + b"\0"
        text += b"\0" * (-len(text) % 4)
        item = self.new()
        self.send(
            2,
            0,
            struct.pack("=II", self.globals[name], len(name) + 1)
            + text
            + struct.pack("=II", 1, item),
        )
        return item


def main(layout, variant, options, mods, key):
    text, code, shift = keymap(layout, variant, options, key)
    mask = 0
    for name in filter(None, mods.split(",")):
        mask |= MODIFIERS[name]
    if shift:
        mask |= MODIFIERS["shift"]
    wayland = Wayland()
    wayland.send(1, 1, struct.pack("=I", wayland.new()))
    wayland.sync()
    seat, manager = wayland.bind(SEAT), wayland.bind(MANAGER)
    keyboard = wayland.new()
    wayland.send(manager, 0, struct.pack("=II", seat, keyboard))
    fd = os.memfd_create("keymap")
    os.write(fd, text + b"\0")
    wayland.send(keyboard, 0, struct.pack("=II", 1, len(text) + 1), fd)
    wayland.sync()

    def modifiers(value):
        wayland.send(keyboard, 2, struct.pack("=IIII", value, 0, 0, 0))

    def press(state):
        now = int(time.monotonic() * 1000) & 0xFFFFFFFF
        wayland.send(keyboard, 1, struct.pack("=III", now, code - 8, state))

    try:
        modifiers(mask)
        press(1)
        wayland.sync()
        time.sleep(0.01)
    finally:
        press(0)
        modifiers(0)
        wayland.sync()
    # An input method hands the key on. It must be able to before the keyboard goes.
    time.sleep(0.05)
    wayland.send(keyboard, 3)
    wayland.sync()


if __name__ == "__main__":
    main(*sys.argv[1:6])
