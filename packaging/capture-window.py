"""Save a native ClipFit window with a decoded test frame for the Store listing."""
import ctypes
from ctypes import wintypes
from pathlib import Path
import struct
import sys
import time
import zlib


def has_preview(pixels, width):
    """Detect the sunset in the central preview, excluding sidebar thumbnails."""
    sun = mountain = 0
    for y in range(110, 455, 4):
        for x in range(350, 1060, 4):
            pos = (y * width + x) * 4
            b, g, r = pixels[pos:pos + 3]
            sun += r > 220 and g > 160 and b < 210
            mountain += b > 120 and b - r > 25 and b - g > 25
    return sun >= 25 and mountain >= 75


def has_panel(pixels, width, left, right):
    """Check for visible panel backgrounds without targeting specific buttons."""
    bright = total = 0
    for y in range(105, 445, 8):
        for x in range(left, right, 8):
            pos = (y * width + x) * 4
            bright += min(pixels[pos:pos + 3]) > 220
            total += 1
    return bright * 5 > total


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
    bounds = native(user, "GetWindowRect", flag, handle, ctypes.POINTER(wintypes.RECT))
    flush = native(gdi, "GdiFlush", flag)
    set_position = native(user, "SetWindowPos", flag, handle, handle, integer,
                          integer, integer, integer, uint)
    native(user, "SetProcessDPIAware", flag)()
    width, height = 1366, 768
    display_width = native(user, "GetSystemMetrics", integer, integer)(0)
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
    def snapshot():
        if not print_window(window, dc, 2):
            return None
        flush()
        return ctypes.string_at(bits, width * height * 4)

    try:
        deadline = time.monotonic() + 40
        while time.monotonic() < deadline:
            time.sleep(.5)
            rect = wintypes.RECT()
            if not bounds(window, ctypes.byref(rect)):
                raise ctypes.WinError(ctypes.get_last_error())
            if rect.right - rect.left != width or rect.bottom - rect.top != height:
                if not set_position(window, 0, 0, 0, width, height, 0x0014):
                    raise ctypes.WinError(ctypes.get_last_error())
                continue
            pixels = snapshot()
            if pixels is None or not has_preview(pixels, width):
                continue
            # Wait until outstanding thumbnail and timeline updates have landed.
            time.sleep(1.)
            pixels = snapshot()
            if pixels is None or not has_preview(pixels, width):
                continue
            if display_width < width:
                # Move the exact same window, preserving its size, contents
                # and all pixel coordinates. This exposes the off-screen
                # inspector to the 1024-wide desktop used by hosted runners.
                if not set_position(window, 0, display_width-width, 0, width, height, 0x0014):
                    raise ctypes.WinError(ctypes.get_last_error())
                time.sleep(.8)
                right = snapshot()
                if right is None:
                    raise RuntimeError("Could not capture right side of native window.")
                row = width * 4
                mid = row // 2
                pixels = b"".join(pixels[i:i+mid] + right[i+mid:i+row] for i in range(0, len(pixels), row))
            if not (has_panel(pixels, width, 30, 300) and
                    has_panel(pixels, width, 1120, 1330) and has_preview(pixels, width)):
                raise RuntimeError("The editor panels or preview did not render fully.")
            break
        else:
            raise RuntimeError("The editor did not render the 1366x768 example within 40 seconds.")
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
