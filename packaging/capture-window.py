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
            # Require the warm sunset, violet mountains and the far card.
            # Reject unloaded previews and partially clipped windows.
            sun = mountain = card = 0
            for y in range(180, 450, 4):
                for x in range(40, 700, 4):
                    at = (y * width + x) * 4
                    b, g, r = pixels[at:at+3]
                    sun += r > 220 and g > 160 and b < 210
                    mountain += b > 120 and b-r > 25 and b-g > 25
                at = (y * width + width - 75) * 4
                card += min(pixels[at:at+3]) > 230
            if min(sun, mountain, card) >= 25:
                # A 1024-wide desktop can leave off-screen widgets unpainted.
                # Bring the right half into view and read those same pixels
                # from the unchanged window. Keep the original coordinates.
                display_width = native(user, "GetSystemMetrics", integer, integer)(0)
                if display_width < width:
                    if not set_position(window, 0, display_width-width, 0, width, height, 0x0014):
                        raise ctypes.WinError(ctypes.get_last_error())
                    time.sleep(.8)
                    if not print_window(window, dc, 2):
                        raise RuntimeError("Could not capture right side of native window.")
                    native(gdi, "GdiFlush", flag)()
                    right = ctypes.string_at(bits, width * height * 4)
                    row = width * 4
                    mid = row // 2
                    pixels = b"".join(pixels[i:i+mid] + right[i+mid:i+row] for i in range(0, len(pixels), row))
                for x, y in [(1110, 48), (1100, 223), (1100, 275)]:
                    pos = (y * width + x) * 4
                    if min(pixels[pos:pos+3]) < 225:
                        raise RuntimeError("Incomplete native rendering on the right side of the window.")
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
