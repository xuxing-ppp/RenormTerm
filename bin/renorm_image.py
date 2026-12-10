"""Image preview input and viewport, shared by the AppKit and timg backends."""

import base64
import fcntl
import json
from math import ceil, isfinite
import os
import re
import select
import signal
import struct
import subprocess as sp
import sys
import termios
import tty


ESCAPE_WAIT = 0.15
ARROWS = {b"A": (0, -1), b"B": (0, 1), b"C": (1, 0), b"D": (-1, 0)}
CSI = re.compile(rb"[0-?]*[ -/]*[@-~]")
SGR_MOUSE = re.compile(rb"<(\d+);\d+;\d+M")
CELL_SIZE = re.compile(rb"6;(\d+);(\d+)t")
CONTROL_STRING_END = re.compile(rb"\x07|\x1b\\")
KITTY_CHUNK = re.compile(rb"\x1b_G[^;]*;([A-Za-z0-9+/=]*)\x1b\\")
IMAGE_LIMIT = 4096


def load_image(path, helper, timg=None):
    if helper:
        output = sp.check_output([helper, "image", path, str(IMAGE_LIMIT), str(IMAGE_LIMIT)],
                                 stdin=sp.DEVNULL, env=dict(os.environ, RENORM_IMAGE_SIZE="1"))
        if output.startswith(b"\x89PNG\r\n\x1a\n"):
            size, png = b"", output  # The previously installed helper emits only PNG.
        else:
            size, _, png = output.partition(b"\n")
    else:
        # With all streams redirected, timg uses 9x18 cells and leaves our TTY alone.
        geometry = f"-g{IMAGE_LIMIT // 9}x{IMAGE_LIMIT // 18}"
        result = sp.run([timg or "timg", "-pk", "-I", "-E", "--frames=1", "--threads=2",
                         "--title=RenormTerm:%wx%h", geometry, path],
                        stdin=sp.DEVNULL, capture_output=True, start_new_session=True)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace").strip() or "timg could not render the image")
        output = result.stdout
        title = re.search(rb"RenormTerm:(\d+x\d+)", output)
        size = title[1] if title else b""
        png = b"".join(base64.b64decode(match[1]) for match in KITTY_CHUNK.finditer(output))
    if len(png) < 24 or not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RuntimeError("The image backend did not return a PNG")
    raster = struct.unpack_from(">II", png, 16)
    original = tuple(map(int, size.split(b"x"))) if re.fullmatch(rb"[1-9]\d*x[1-9]\d*", size) else raster
    return png, raster, original


def transmit_png(output, png, image_id):
    # A 3072-byte slice encodes to the Kitty protocol's 4096-byte chunk limit.
    for offset in range(0, len(png), 3072):
        header = f"a=t,f=100,i={image_id},q=2," if offset == 0 else ""
        end = offset + 3072
        more = int(end < len(png))
        output.write(f"\x1b_G{header}m={more};".encode() + base64.b64encode(png[offset:end]) + b"\x1b\\")


def wheel(button):
    return {64: b"+", 65: b"-"}.get(button & ~28)


def input_events(data):
    """Consume complete input tokens, leaving a partial terminal sequence buffered."""
    while data:
        if data[0] != 27:
            yield bytes(data[:1])
            del data[:1]
            continue
        if len(data) == 1:
            return
        prefix = data[1]
        if prefix == 27:
            del data[:1]
        elif prefix in b"[O":
            match = CSI.match(data, 2)
            if not match:
                # A new escape can resynchronize an interrupted sequence.
                next_escape = data.find(b"\x1b", 2)
                if next_escape < 0:
                    return
                del data[:next_escape]
                continue
            end = match.end()
            sequence = match[0]
            event = ARROWS.get(sequence)
            if prefix == ord("["):
                if sequence == b"M":
                    if len(data) < end + 3:
                        return
                    event = wheel(data[end] - 32)
                    end += 3
                elif mouse := SGR_MOUSE.fullmatch(sequence):
                    event = wheel(int(mouse[1]))
                elif size := CELL_SIZE.fullmatch(sequence):
                    event = (int(size[2]), int(size[1]))
            del data[:end]
            if event is not None:
                yield event
        elif prefix in b"]PX^_":
            end = CONTROL_STRING_END.search(data, 2)
            if not end:
                return
            del data[:end.end()]
        else:
            # Meta/Alt combinations are unbound.
            del data[:2]


class Viewport:
    def __init__(self):
        self.scale = None
        self.center = (0.5, 0.5)

    def update(self, key, original, capacity):
        fit = min(space / pixels for space, pixels in zip(capacity, original))
        scale = self.scale if self.scale is not None else fit
        if key in (b"+", b"=", b"-"):
            factor = 0.8 if key == b"-" else 1.25
            self.scale = min(max(1, fit) * 16, max(min(1, fit) / 16, scale * factor))
        elif key in (b"0", b"1"):
            self.scale = None if key == b"0" else 1
            self.center = (0.5, 0.5)
        elif key in ARROWS.values():
            centers = []
            for center, step, space, pixels in zip(self.center, key, capacity, original):
                fraction = min(1, space / (scale * pixels))
                centers.append(min(1 - fraction / 2, max(fraction / 2, center + step * fraction / 4)))
            self.center = tuple(centers)
        else:
            return False
        return True

    def placement(self, original, raster, cells, cell_pixels):
        capacity = tuple(count * pixels for count, pixels in zip(cells, cell_pixels))
        scale = self.scale if self.scale is not None else min(
            space / pixels for space, pixels in zip(capacity, original))
        centers, offsets, crops, starts, spans = [], [], [], [], []
        for size, encoded, count, pixels, space, center in zip(
                original, raster, cells, cell_pixels, capacity, self.center):
            scaled = size * scale
            fraction = min(1, space / scaled)
            center = min(1 - fraction / 2, max(fraction / 2, center))
            crop = max(1, round(encoded * fraction))
            offset = min(encoded - crop, max(0, round(encoded * (center - fraction / 2))))
            # Ignore floating-point noise before rounding up to a whole cell.
            span = min(count, max(1, ceil(round(scaled / pixels, 12))))
            centers.append(center)
            offsets.append(offset)
            crops.append(crop)
            starts.append(1 + (count - span) // 2)
            spans.append(span)
        self.center = tuple(centers)
        x, y = offsets
        width, height = crops
        col, row = starts
        cols, rows = spans
        sizing = "" if scale == 1 and original == raster else f",c={cols},r={rows}"
        return f"\x1b[{row};{col}H", f"x={x},y={y},w={width},h={height}{sizing}"


def view(path, helper, state_path=None, timg=None):
    fd = sys.stdin.fileno()
    if not os.isatty(fd):
        raise RuntimeError("Image preview requires a terminal")
    output = sys.stdout.buffer
    previous = termios.tcgetattr(fd)
    image_id = os.getpid()
    delete_image = f"\x1b_Ga=d,d=I,i={image_id},q=2;\x1b\\".encode()
    delete_placement = f"\x1b_Ga=d,d=i,i={image_id},q=2;\x1b\\".encode()
    viewport = Viewport()
    if state_path and state_path.is_file():
        try:
            state = json.loads(state_path.read_text())
            scale, center = state.get("scale"), state.get("center")
            if isinstance(scale, (float, int)) and isfinite(scale) and scale > 0:
                viewport.scale = scale
            if isinstance(center, list) and len(center) == 2 and all(
                    isinstance(value, (float, int)) and 0 <= value <= 1 for value in center):
                viewport.center = tuple(center)
        except (ValueError, OSError, AttributeError):
            pass

    def save_viewport():
        if state_path:
            temporary = state_path.with_suffix(".tmp")
            try:
                temporary.write_text(json.dumps({"scale": viewport.scale, "center": viewport.center}))
                temporary.replace(state_path)
            except OSError:
                pass

    data = bytearray()
    redraw = reload = True
    ready_written = False
    window = None
    reported_cell = (8, 16)

    def resized(_signal, _frame):
        nonlocal window
        window = None

    def stop(_signal, _frame):
        raise KeyboardInterrupt

    handlers = {}
    try:
        for sig, handler in ((signal.SIGTERM, stop), (signal.SIGHUP, stop), (signal.SIGWINCH, resized)):
            handlers[sig] = signal.signal(sig, handler)
        tty.setraw(fd)
        output.write(b"\x1b[?1049h\x1b[?25l\x1b[?1000h\x1b[?1006h")
        output.flush()
        while True:
            size = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, bytes(8)))
            if size != window:
                window = size
                rows, cols, width, height = size
                cells = (max(1, cols - 2), max(1, rows - 2))
                if not (width and height):
                    output.write(b"\x1b[16t")
                redraw = True
            cell_pixels = (max(1, width // cols), max(1, height // rows)) \
                if width and height and cols and rows else reported_cell
            if reload:
                png, raster, original = load_image(path, helper, timg)
                output.write(delete_image)
                transmit_png(output, png, image_id)
                del png
                reload = False
                redraw = True
            if redraw:
                cursor, placement = viewport.placement(original, raster, cells, cell_pixels)
                output.write(delete_placement)
                output.write(f"\x1b[2J{cursor}\x1b_Ga=p,i={image_id},q=2,C=1,{placement};\x1b\\".encode())
                output.flush()
                save_viewport()
                if state_path and not ready_written:
                    try:
                        state_path.with_name("ready").write_text("")
                    except OSError:
                        pass
                    ready_written = True
                redraw = False

            escape = data == b"\x1b"
            timeout = ESCAPE_WAIT if escape else (0.5 if data else 0.2)
            if not select.select([fd], [], [], timeout)[0]:
                if escape:
                    return
                data.clear()
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                return
            data.extend(chunk)
            for event in input_events(data):
                if event == b"q":
                    return
                if event == b"r":
                    reload = True
                elif isinstance(event, tuple) and min(event) > 0:
                    if event != reported_cell:
                        reported_cell = event
                        redraw = True
                else:
                    capacity = tuple(count * pixels for count, pixels in zip(cells, cell_pixels))
                    redraw = viewport.update(event, original, capacity) or redraw
    except KeyboardInterrupt:
        pass
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSAFLUSH, previous)
            output.write(delete_image + b"\x1b[?1006l\x1b[?1000l\x1b[?1049l\x1b[?25h")
            output.flush()
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
