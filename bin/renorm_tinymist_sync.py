#!/usr/bin/env python3
"""Small stdio-to-WebSocket bridge for Tinymist's preview data plane.

stdin:  {"command":"src","page":1,"x":10.0,"y":20.0}
stdout: {"event":"ready"} / {"event":"jump","positions":[...]} / ...
"""

import base64
import hashlib
import json
import os
import selectors
import socket
import struct
import sys
import time

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_FRAME = 64 * 1024 * 1024
CONNECT_TIMEOUT = 5.0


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


def frame(opcode, payload):
    mask = os.urandom(4)
    length = len(payload)
    if length < 126:
        header = struct.pack("!BB", 0x80 | opcode, 0x80 | length)
    elif length < 65536:
        header = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, length)
    else:
        header = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, length)
    masked = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
    return header + mask + masked


def send_text(sock, text):
    sock.sendall(frame(0x1, text.encode("utf-8")))


def parse_frames(buffer):
    messages = []
    while len(buffer) >= 2:
        first, second = buffer[0], buffer[1]
        fin = bool(first & 0x80)
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F
        offset = 2
        if length == 126:
            if len(buffer) < 4:
                break
            length = struct.unpack_from("!H", buffer, 2)[0]
            offset = 4
        elif length == 127:
            if len(buffer) < 10:
                break
            length = struct.unpack_from("!Q", buffer, 2)[0]
            offset = 10
        if length > MAX_FRAME:
            return None, b""
        mask = None
        if masked:
            if len(buffer) < offset + 4:
                break
            mask = buffer[offset:offset + 4]
            offset += 4
        if len(buffer) < offset + length:
            break
        payload = buffer[offset:offset + length]
        buffer = buffer[offset + length:]
        if mask:
            payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        messages.append((fin, opcode, payload))
    return messages, buffer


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


def run(port):
    sock, pending = connect(port)
    emit({"event": "ready"})
    selector = selectors.DefaultSelector()
    selector.register(sys.stdin.buffer, selectors.EVENT_READ, "stdin")
    selector.register(sock, selectors.EVENT_READ, "socket")
    fragment = bytearray()
    fragment_opcode = None
    stdin_buffer = b""
    try:
        while True:
            for key, _ in selector.select():
                if key.data == "stdin":
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        return
                    stdin_buffer += chunk
                    while b"\n" in stdin_buffer:
                        line, stdin_buffer = stdin_buffer.split(b"\n", 1)
                        if not line.strip():
                            continue
                        try:
                            command = json.loads(line)
                        except ValueError:
                            emit({"event": "error", "message": "invalid bridge command"})
                            continue
                        if command.get("command") == "src":
                            payload = json.dumps({
                                "page_no": int(command["page"]),
                                "x": float(command["x"]),
                                "y": float(command["y"]),
                            }, separators=(",", ":"))
                            send_text(sock, "src-point " + payload)
                        elif command.get("command") == "quit":
                            return
                        else:
                            emit({"event": "error", "message": "unknown bridge command"})
                else:
                    chunk = sock.recv(65536)
                    if not chunk:
                        emit({"event": "closed"})
                        return
                    pending += chunk
                    messages, pending = parse_frames(pending)
                    if messages is None:
                        emit({"event": "error", "message": "Tinymist frame is too large"})
                        return
                    for fin, opcode, payload in messages:
                        if opcode == 0x8:
                            emit({"event": "closed"})
                            return
                        if opcode == 0x9:
                            sock.sendall(frame(0xA, payload))
                            continue
                        if opcode == 0xA:
                            continue
                        if opcode in (0x1, 0x2):
                            fragment = bytearray(payload)
                            fragment_opcode = opcode
                        elif opcode == 0x0 and fragment_opcode is not None:
                            fragment.extend(payload)
                        else:
                            continue
                        if not fin:
                            continue
                        if fragment_opcode in (0x1, 0x2):
                            found = positions(bytes(fragment))
                            if found is not None:
                                emit({"event": "jump", "positions": found})
                        fragment = bytearray()
                        fragment_opcode = None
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
    except (OSError, RuntimeError, ValueError) as error:
        emit({"event": "error", "message": str(error)})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
