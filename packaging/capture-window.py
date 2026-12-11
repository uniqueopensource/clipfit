"""Save a native ClipFit window with a decoded test frame for the Store listing."""
import ctypes
from ctypes import wintypes
from pathlib import Path
import struct
import sys
import time
import zlib


def main(window, output):
    user = ctypes.WinDLL("user32", use_last_error=True)
    gdi = ctypes.WinDLL("gdi32", use_last_error=True)

    def native(dll, name, returns, *args):
        function = getattr(dll, name)
        function.argtypes = list(args)
        function.restype = returns
        return function

    handle = wintypes.HANDLE
    uint = wintypes.UINT
    integer = ctypes.c_int
    pointer = ctypes.c_void_p
    flag = wintypes.BOOL
    get_dc = native(user, "GetDC", handle, handle)
    release_dc = native(user, "ReleaseDC", integer, handle, handle)
    create_dc = native(gdi, "CreateCompatibleDC", handle, handle)
    delete_dc = native(gdi, "DeleteDC", flag, handle)
    create_dib = native(gdi, "CreateDIBSection", handle, handle, pointer, uint,
                        ctypes.POINTER(pointer), handle, wintypes.DWORD)
    select = native(gdi, "SelectObject", handle, handle, handle)
    delete = native(gdi, "DeleteObject", flag, handle)
    print_window = native(user, "PrintWindow", flag, handle, handle, uint)
    set_position = native(user, "SetWindowPos", flag, handle, handle, integer,
                          integer, integer, integer, uint)
    native(user, "SetProcessDPIAware", flag)()
    width, height = 1366, 768
    if not set_position(window, 0, 0, 0, width, height, 0x0014):
        raise ctypes.WinError(ctypes.get_last_error())
    screen = get_dc(None)
    dc = create_dc(screen)
    bits = pointer()
    # Negative DIB height returns the top row first. RGBX data is stored as BGRA.
    header = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0)
    bitmap = create_dib(screen, ctypes.create_string_buffer(header), 0, ctypes.byref(bits), None, 0)
    if not (screen and dc and bitmap and bits):
        raise OSError("Windows could not allocate the native capture surface")
    old = select(dc, bitmap)
    try:
        for _ in range(45):
            time.sleep(.5)
            if not print_window(window, dc, 2):
                continue
            native(gdi, "GdiFlush", flag)()
            pixels = ctypes.string_at(bits, width * height * 4)
            # The real synthetic source has saturated reds, greens and blues. A blank
            # or unloaded window (including the purple empty drop zone) cannot pass.
            colors = [0, 0, 0]
            for y in range(140, 500, 4):
                for x in range(40, 700, 4):
                    at = (y * width + x) * 4
                    b, g, r = pixels[at:at + 3]
                    for j, (a, c, d) in enumerate(((r, g, b), (g, r, b), (b, r, g))):
                        if a > 135 and a - max(c, d) > 80:
                            colors[j] += 1
            if min(colors) >= 25:
                break
        else:
            raise RuntimeError("The native screenshot had no recognizable sample video preview.")
    finally:
        select(dc, old)
        delete(bitmap)
        delete_dc(dc)
        release_dc(None, screen)
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = pixels[2::4], pixels[1::4], pixels[0::4]
    stride = width * 3
    rows = b"".join(b"\x00" + rgb[i:i + stride] for i in range(0, len(rgb), stride))

    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    output.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
                       chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


if __name__ == "__main__":
    main(int(sys.argv[1]), Path(sys.argv[2]))
