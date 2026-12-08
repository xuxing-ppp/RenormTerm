#!/usr/bin/env python3
"""Focused tests for the Tinymist preview WebSocket bridge."""

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/renorm_tinymist_sync.py"
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

spec = importlib.util.spec_from_file_location("renorm_tinymist_sync", SCRIPT)
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


def server_frame(opcode, payload, fin=True):
    first = (0x80 if fin else 0) | opcode
    length = len(payload)
    if length < 126:
        header = struct.pack("!BB", first, length)
    elif length < 65536:
        header = struct.pack("!BBH", first, 126, length)
    else:
        header = struct.pack("!BBQ", first, 127, length)
    return header + payload


def server_header(opcode, length, fin=True):
    first = (0x80 if fin else 0) | opcode
    if length < 126:
        return struct.pack("!BB", first, length)
    if length < 65536:
        return struct.pack("!BBH", first, 126, length)
    return struct.pack("!BBQ", first, 127, length)


def read_exact(conn, count):
    data = b""
    while len(data) < count:
        chunk = conn.recv(count - len(data))
        if not chunk:
            raise EOFError
        data += chunk
    return data


def read_client_frame(conn):
    first, second = read_exact(conn, 2)
    length = second & 0x7F
    if length == 126:
        length = struct.unpack("!H", read_exact(conn, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", read_exact(conn, 8))[0]
    mask = read_exact(conn, 4) if second & 0x80 else None
    payload = read_exact(conn, length)
    if mask:
        payload = bytes(value ^ mask[index & 3] for index, value in enumerate(payload))
    return first & 0x0F, payload


class WebSocketServer:
    def __init__(self, serve, handshake_extra=b""):
        self.serve = serve
        self.handshake_extra = handshake_extra
        self.socket = socket.socket()
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.listen(1)
        self.port = self.socket.getsockname()[1]
        self.error = None
        self.conn = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            self.conn, _ = self.socket.accept()
            request = b""
            while b"\r\n\r\n" not in request:
                chunk = self.conn.recv(4096)
                if not chunk:
                    raise EOFError
                request += chunk
            headers = {}
            for line in request.split(b"\r\n")[1:]:
                name, _, value = line.partition(b":")
                headers[name.strip().lower()] = value.strip()
            accept = base64.b64encode(hashlib.sha1(
                headers[b"sec-websocket-key"] + GUID.encode()).digest())
            self.conn.sendall(
                b"HTTP/1.1 101 Switching Protocols\r\n"
                b"Upgrade: websocket\r\n"
                b"Connection: Upgrade\r\n"
                b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n"
                + self.handshake_extra)
            self.serve(self.conn)
        except Exception as error:  # pragma: no cover - surfaced by tests
            self.error = error
        finally:
            if self.conn is not None:
                try:
                    self.conn.close()
                except OSError:
                    pass
            self.socket.close()

    def join(self):
        self.thread.join(5)
        if self.error:
            raise self.error


def start_bridge(port):
    return subprocess.Popen(
        [sys.executable, "-B", str(SCRIPT), str(port)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def read_event(process, timeout=5):
    ready, _, _ = select.select([process.stdout], [], [], timeout)
    if not ready:
        raise AssertionError("bridge did not produce an event")
    line = process.stdout.readline()
    if not line:
        raise AssertionError(process.stderr.read())
    return json.loads(line)


def finish(process):
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise AssertionError("bridge did not exit")
    if process.returncode != 0:
        raise AssertionError(process.stderr.read())


class ParserTests(unittest.TestCase):
    def test_large_irrelevant_frame_is_discarded_and_sync_continues(self):
        parser = bridge.WebSocketParser()
        length = 65 * 1024 * 1024
        self.assertEqual(parser.feed(server_header(2, length)), [])
        self.assertLess(parser.retained(), 4096)
        chunk = b"render" * 10922
        sent = 0
        while sent < length:
            part = chunk[: min(len(chunk), length - sent)]
            self.assertEqual(parser.feed(part), [])
            self.assertLess(parser.retained(), 4096)
            sent += len(part)
        events = parser.feed(server_frame(2, b"jump,2 10 20"))
        self.assertEqual(events, [("message", b"jump,2 10 20")])
        self.assertEqual(bridge.positions(events[0][1]),
                         [{"page": 2, "x": 10.0, "y": 20.0}])

    def test_fragmented_sync_with_interleaved_control_frame(self):
        parser = bridge.WebSocketParser()
        data = (
            server_frame(2, b"new,ignored", fin=False)
            + server_frame(0, b"-render", fin=True)
            + server_frame(2, b"jum", fin=False)
            + server_frame(9, b"ping")
            + server_frame(0, b"p,1 ", fin=False)
            + server_frame(0, b"2 3", fin=True)
        )
        self.assertEqual(parser.feed(data[0:1]), [])
        self.assertEqual(parser.feed(data[1:7]), [])
        events = parser.feed(data[7:])
        self.assertEqual(events, [("ping", b"ping"), ("message", b"jump,1 2 3")])

    def test_partial_headers_payloads_and_multiple_frames(self):
        payload = b"jump," + b"0 0 0," * 30 + b"1 2 3"
        data = (
            server_frame(1, b"unrelated")
            + server_frame(2, payload)
            + server_header(2, 65536)
            + b"x" * 65536
        )
        parser = bridge.WebSocketParser()
        events = []
        for value in data:
            events.extend(parser.feed(bytes((value,))))
        self.assertEqual(events, [("message", payload)])
        self.assertLess(parser.retained(), 4096)

    def test_oversized_sync_message_is_bounded_and_skipped(self):
        parser = bridge.WebSocketParser()
        length = bridge.MAX_SYNC_MESSAGE + 1
        self.assertEqual(parser.feed(server_header(2, length)), [])
        chunk = b"jump," + b"0 0 0," * 8192
        sent = 0
        while sent < length:
            part = chunk[: min(len(chunk), length - sent)]
            self.assertEqual(parser.feed(part), [])
            self.assertLess(parser.retained(), bridge.MAX_SYNC_MESSAGE + 4096)
            sent += len(part)
        self.assertEqual(parser.feed(server_frame(2, b"jump,3 4 5")),
                         [("message", b"jump,3 4 5")])


class BridgeProcessTests(unittest.TestCase):
    def test_handshake_leftover_large_frame_and_sync(self):
        length = 65 * 1024 * 1024

        def serve(conn):
            conn.sendall(server_header(2, length))
            chunk = b"x" * 65536
            sent = 0
            while sent < length:
                part = chunk[: min(len(chunk), length - sent)]
                conn.sendall(part)
                sent += len(part)
            conn.sendall(server_frame(2, b"jump,4 5 6"))
            opcode, _ = read_client_frame(conn)
            if opcode == 0x8:
                conn.sendall(server_frame(0x8, b""))

        server = WebSocketServer(serve, handshake_extra=server_frame(2, b"new,leftover"))
        process = start_bridge(server.port)
        try:
            self.assertEqual(read_event(process), {"event": "ready"})
            self.assertEqual(read_event(process), {
                "event": "jump", "positions": [{"page": 4, "x": 5.0, "y": 6.0}]})
            process.stdin.write('{"command":"quit"}\n')
            process.stdin.flush()
            finish(process)
        finally:
            if process.poll() is None:
                process.kill()
            process.stdin.close()
            process.stdout.close()
            process.stderr.close()
            server.join()

    def test_remote_close_and_peer_disconnect(self):
        def close_serve(conn):
            conn.sendall(server_frame(0x8, struct.pack("!H", 1000)))
            read_client_frame(conn)

        server = WebSocketServer(close_serve)
        process = start_bridge(server.port)
        try:
            self.assertEqual(read_event(process), {"event": "ready"})
            self.assertEqual(read_event(process), {"event": "closed"})
            finish(process)
        finally:
            process.stdin.close()
            process.stdout.close()
            process.stderr.close()
            server.join()

        server = WebSocketServer(lambda conn: conn.close())
        process = start_bridge(server.port)
        try:
            self.assertEqual(read_event(process), {"event": "ready"})
            self.assertEqual(read_event(process), {"event": "closed"})
            finish(process)
        finally:
            process.stdin.close()
            process.stdout.close()
            process.stderr.close()
            server.join()

    def test_close_handshake_is_bounded_when_peer_does_not_reply(self):
        def serve(conn):
            read_client_frame(conn)
            time.sleep(2)

        server = WebSocketServer(serve)
        process = start_bridge(server.port)
        try:
            self.assertEqual(read_event(process), {"event": "ready"})
            started = time.monotonic()
            process.stdin.write('{"command":"quit"}\n')
            process.stdin.flush()
            finish(process)
            self.assertLess(time.monotonic() - started, 2.5)
        finally:
            process.stdin.close()
            process.stdout.close()
            process.stderr.close()
            server.join()


if __name__ == "__main__":
    unittest.main(verbosity=2)
