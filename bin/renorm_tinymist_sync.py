#!/usr/bin/env python3
"""Small stdio-to-WebSocket bridge for Tinymist's preview data plane.

stdin:  {"command":"src","page":1,"x":10.0,"y":20.0}
stdout: {"event":"ready"} / {"event":"jump","positions":[...]} / ...
"""

import base64
import hashlib
import json
import os
import select
import selectors
import socket
import struct
import sys
import time

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CONNECT_TIMEOUT = 5.0
READ_SIZE = 65536
WRITE_TIMEOUT = 1.0
CLOSE_TIMEOUT = 1.0
MAX_SYNC_MESSAGE = 1024 * 1024
SYNC_PREFIXES = (b"jump,",)
MAX_SYNC_PREFIX = max(len(prefix) for prefix in SYNC_PREFIXES)


def emit(message):
    sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def connect(port):
    deadline = time.monotonic() + CONNECT_TIMEOUT
    while True:
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=1.0)
            break
        except OSError as error:
            if time.monotonic() >= deadline:
                raise error
            time.sleep(0.05)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    request = (
        "GET / HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        f"Origin: http://127.0.0.1:{port}\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n"
        "\r\n"
    )
    sock.sendall(request.encode("ascii"))
    response = b""
    while b"\r\n\r\n" not in response:
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("Tinymist closed the WebSocket handshake")
        response += chunk
        if len(response) > 65536:
            raise RuntimeError("Tinymist WebSocket handshake is too large")
    head, rest = response.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    if not lines or " 101 " not in lines[0]:
        raise RuntimeError("Tinymist did not upgrade the WebSocket")
    expected = base64.b64encode(
        hashlib.sha1((key + GUID).encode("ascii")).digest()
    ).decode("ascii")
    headers = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    if headers.get("sec-websocket-accept") != expected:
        raise RuntimeError("Tinymist returned an invalid WebSocket accept key")
    sock.setblocking(False)
    return sock, rest


def encode_frame(opcode, payload):
    mask = os.urandom(4)
    length = len(payload)
    if length < 126:
        header = struct.pack("!BB", 0x80 | opcode, 0x80 | length)
    elif length < 65536:
        header = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, length)
    else:
        header = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, length)
    masked = bytearray(payload)
    for index in range(length):
        masked[index] ^= mask[index & 3]
    return header + mask + bytes(masked)


def send_frame(sock, opcode, payload, timeout=WRITE_TIMEOUT):
    data = encode_frame(opcode, payload)
    view = memoryview(data)
    sent = 0
    deadline = time.monotonic() + timeout
    while sent < len(data):
        try:
            count = sock.send(view[sent:])
        except BlockingIOError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("WebSocket write timed out")
            select.select([], [sock], [], remaining)
            continue
        if count <= 0:
            raise ConnectionError("WebSocket write failed")
        sent += count


def send_text(sock, text):
    send_frame(sock, 0x1, text.encode("utf-8"))


def positions(payload):
    text = payload.decode("utf-8", "replace")
    if not text.startswith("jump,"):
        return None
    result = []
    for part in text[5:].split(","):
        fields = part.strip().split()
        if len(fields) < 3:
            continue
        try:
            page, x, y = (float(value) for value in fields[:3])
        except ValueError:
            continue
        result.append({"page": int(page), "x": x, "y": y})
    return result


class MessageAccumulator:
    """Keeps only synchronization messages and never a complete render frame."""

    def __init__(self):
        self.keep = None
        self.head = bytearray()
        self.data = None
        self.opcode = None
        self.overflow = False

    def reset(self):
        self.keep = None
        self.head = bytearray()
        self.data = None
        self.opcode = None
        self.overflow = False

    def retained(self):
        return len(self.head) + (len(self.data) if self.data is not None else 0)

    def feed(self, chunk, fin, opcode):
        if opcode in (0x1, 0x2):
            # A new data message abandons an incomplete fragmented message.
            self.reset()
            self.opcode = opcode
        elif opcode != 0 or self.opcode is None:
            return None

        view = memoryview(chunk)
        if self.keep is None:
            take = min(len(view), MAX_SYNC_PREFIX - len(self.head))
            if take:
                self.head.extend(view[:take])
                view = view[take:]
            head = bytes(self.head)
            if any(prefix.startswith(head) for prefix in SYNC_PREFIXES):
                if any(head.startswith(prefix) for prefix in SYNC_PREFIXES):
                    self.keep = True
                    self.data = bytearray(head)
                else:
                    # Still only a prefix; the whole chunk was consumed.
                    if fin:
                        self.reset()
                    return None
            else:
                self.keep = False
                if fin:
                    self.reset()
                return None

        if self.keep is True:
            remaining = MAX_SYNC_MESSAGE - len(self.data)
            if len(view) > remaining:
                self.overflow = True
                self.keep = False
                self.data = None
            elif view:
                self.data.extend(view)

        if not fin:
            return None
        if self.keep is True and not self.overflow and self.data is not None:
            result = ("message", bytes(self.data))
        else:
            result = None
        self.reset()
        return result


class WebSocketParser:
    """Incrementally parses frames, discarding unrelated payloads in place."""

    def __init__(self):
        self.buffer = bytearray()
        self.frame = None
        self.message = MessageAccumulator()

    def retained(self):
        return len(self.buffer) + self.message.retained()

    def _start_frame(self, at):
        buffer = self.buffer
        if len(buffer) - at < 2:
            return None
        first, second = buffer[at], buffer[at + 1]
        fin = bool(first & 0x80)
        opcode = first & 0x0F
        if first & 0x70:
            raise ValueError("WebSocket reserved bits are set")
        masked = bool(second & 0x80)
        length = second & 0x7F
        offset = at + 2
        if length == 126:
            if len(buffer) - offset < 2:
                return None
            length = struct.unpack_from("!H", buffer, offset)[0]
            offset += 2
        elif length == 127:
            if len(buffer) - offset < 8:
                return None
            length = struct.unpack_from("!Q", buffer, offset)[0]
            offset += 8
        mask = None
        if masked:
            if len(buffer) - offset < 4:
                return None
            mask = bytes(buffer[offset:offset + 4])
            offset += 4
        if opcode >= 0x8 and (not fin or length > 125):
            raise ValueError("invalid WebSocket control frame")
        return {
            "fin": fin,
            "opcode": opcode,
            "mask": mask,
            "mask_offset": 0,
            "remaining": length,
            "payload": bytearray() if opcode >= 0x8 else None,
            "first": True,
            "at": offset,
        }

    def feed(self, data):
        self.buffer.extend(data)
        events = []
        position = 0
        while True:
            if self.frame is None:
                frame = self._start_frame(position)
                if frame is None:
                    break
                self.frame = frame
                position = frame["at"]

            frame = self.frame
            available = len(self.buffer) - position
            if available and frame["remaining"]:
                take = min(available, frame["remaining"])
                chunk = self.buffer[position:position + take]
                if frame["mask"] is not None:
                    mask = frame["mask"]
                    start = frame["mask_offset"]
                    chunk = bytes(
                        value ^ mask[(start + index) & 3]
                        for index, value in enumerate(chunk)
                    )
                    frame["mask_offset"] = (start + take) & 3
                position += take
                frame["remaining"] -= take
                if frame["payload"] is not None:
                    frame["payload"].extend(chunk)
                elif frame["first"]:
                    event = self.message.feed(
                        chunk, frame["fin"] and frame["remaining"] == 0, frame["opcode"])
                    if event is not None:
                        events.append(event)
                    frame["first"] = False
                else:
                    event = self.message.feed(
                        chunk, frame["fin"] and frame["remaining"] == 0, 0)
                    if event is not None:
                        events.append(event)

            if frame["remaining"]:
                break

            if frame["opcode"] >= 0x8:
                if frame["opcode"] == 0x8:
                    events.append(("close", bytes(frame["payload"])))
                elif frame["opcode"] == 0x9:
                    events.append(("ping", bytes(frame["payload"])))
                elif frame["opcode"] == 0xA:
                    events.append(("pong", bytes(frame["payload"])))
                else:
                    events.append(("error", "unsupported WebSocket opcode"))
            elif not frame["first"]:
                pass
            else:
                # A zero-length data frame still starts and finishes a message.
                event = self.message.feed(
                    b"", frame["fin"], frame["opcode"])
                if event is not None:
                    events.append(event)
            self.frame = None

        if position:
            del self.buffer[:position]
        return events


def process_events(events, sock):
    for kind, payload in events:
        if kind == "message":
            found = positions(payload)
            if found is not None:
                emit({"event": "jump", "positions": found})
        elif kind == "ping":
            send_frame(sock, 0xA, payload)
        elif kind == "close":
            try:
                send_frame(sock, 0x8, payload)
            except (OSError, TimeoutError):
                pass
            emit({"event": "closed"})
            return False
        elif kind == "error":
            emit({"event": "error", "message": payload})
            return False
    return True


def close_frame():
    return struct.pack("!H", 1000)


def run(port):
    sock, rest = connect(port)
    emit({"event": "ready"})
    selector = selectors.DefaultSelector()
    selector.register(sys.stdin.buffer, selectors.EVENT_READ, "stdin")
    selector.register(sock, selectors.EVENT_READ, "socket")
    parser = WebSocketParser()
    stdin_buffer = bytearray()
    closing = False
    close_sent = False
    close_deadline = None

    def begin_close():
        nonlocal closing, close_sent, close_deadline
        if closing:
            return
        closing = True
        close_deadline = time.monotonic() + CLOSE_TIMEOUT
        try:
            send_frame(sock, 0x8, close_frame())
            close_sent = True
        except (OSError, TimeoutError):
            pass

    try:
        events = parser.feed(rest)
        if not process_events(events, sock):
            return
        while True:
            timeout = None
            if closing:
                timeout = max(0.0, close_deadline - time.monotonic())
            ready = selector.select(timeout)
            if closing and not ready and time.monotonic() >= close_deadline:
                return
            for key, _ in ready:
                if key.data == "stdin":
                    chunk = os.read(key.fileobj.fileno(), READ_SIZE)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        begin_close()
                        continue
                    stdin_buffer.extend(chunk)
                    while b"\n" in stdin_buffer:
                        line, _, rest = stdin_buffer.partition(b"\n")
                        stdin_buffer = bytearray(rest)
                        if not line.strip():
                            continue
                        try:
                            command = json.loads(line)
                        except ValueError:
                            emit({"event": "error", "message": "invalid bridge command"})
                            continue
                        if command.get("command") == "quit":
                            selector.unregister(key.fileobj)
                            begin_close()
                            break
                        elif closing:
                            continue
                        elif command.get("command") == "src":
                            payload = json.dumps({
                                "page_no": int(command["page"]),
                                "x": float(command["x"]),
                                "y": float(command["y"]),
                            }, separators=(",", ":"))
                            send_text(sock, "src-point " + payload)
                        else:
                            emit({"event": "error", "message": "unknown bridge command"})
                else:
                    chunk = sock.recv(READ_SIZE)
                    if not chunk:
                        emit({"event": "closed"})
                        return
                    events = parser.feed(chunk)
                    for kind, payload in events:
                        if kind == "close":
                            if not close_sent:
                                try:
                                    send_frame(sock, 0x8, payload)
                                except (OSError, TimeoutError):
                                    pass
                            emit({"event": "closed"})
                            return
                        if kind == "ping":
                            send_frame(sock, 0xA, payload)
                        elif kind == "error":
                            emit({"event": "error", "message": payload})
                            return
                        elif kind == "message" and not closing:
                            found = positions(payload)
                            if found is not None:
                                emit({"event": "jump", "positions": found})
            if closing and time.monotonic() >= close_deadline:
                return
    except OSError:
        if not closing:
            raise
    finally:
        selector.close()
        try:
            sock.close()
        except OSError:
            pass


def main():
    if len(sys.argv) != 2:
        print("usage: renorm_tinymist_sync.py PORT", file=sys.stderr)
        return 2
    try:
        port = int(sys.argv[1])
        if port <= 0:
            raise ValueError
    except ValueError:
        print("usage: renorm_tinymist_sync.py PORT", file=sys.stderr)
        return 2
    try:
        run(port)
    except (OSError, RuntimeError, ValueError, TimeoutError) as error:
        emit({"event": "error", "message": str(error)})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
