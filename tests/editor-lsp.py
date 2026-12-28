#!/usr/bin/env python3
"""Minimal offline LSP fixture. Honor the shutdown/exit handshake and EOF."""
import json
import sys

stream = sys.stdin.buffer
while (line := stream.readline()):
    if not line.startswith(b"Content-Length:"):
        continue
    size = int(line.split(b":")[1])
    while stream.readline().strip():
        pass
    request = json.loads(stream.read(size))
    if request.get("method") == "exit":
        break
    if "id" in request:
        result = {"capabilities": {}} if request.get("method") == "initialize" else None
        payload = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}).encode()
        sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(payload) + payload)
        sys.stdout.buffer.flush()
