"""Evaluate one expression in a Steam CEF page through the debug port (read-only use).

Used by build.py to parse-check dist/index.js in Steam's own engine, and by hand to
read what a Steam page holds. Usage: cef_eval.py <page title> <expression, or - for
stdin>. Kept in the repository beside build.py, which needs this version or later,
and not shipped in the plugin's ZIP."""
import base64, json, os, socket, struct, sys, urllib.request
# 2: "-" reads the expression from stdin. build.py checks it.
VERSION = 2
title, expression = sys.argv[1], sys.argv[2]
# "-" reads it from stdin: a whole bundle is longer than one argument may be (128 KiB).
if expression == "-":
    expression = sys.stdin.read()
targets = json.load(urllib.request.urlopen("http://127.0.0.1:8080/json", timeout=3))
path = next(t for t in targets if t["title"] == title)["webSocketDebuggerUrl"].split("127.0.0.1:8080", 1)[1]
sock = socket.create_connection(("127.0.0.1", 8080), timeout=8)
key = base64.b64encode(os.urandom(16)).decode()
sock.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
response = b""
while b"\r\n\r\n" not in response:
    response += sock.recv(4096)
buffer = response.split(b"\r\n\r\n", 1)[1]
payload = json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": expression, "returnByValue": True, "awaitPromise": True}}).encode()
mask = os.urandom(4)
n = len(payload)
header = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else (bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n)))
sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))
def read(k):
    global buffer
    while len(buffer) < k:
        buffer += sock.recv(65536)
    out, buffer = buffer[:k], buffer[k:]
    return out
message = b""
while True:
    first, second = read(2)
    length = second & 0x7F
    if length == 126: length = struct.unpack(">H", read(2))[0]
    elif length == 127: length = struct.unpack(">Q", read(8))[0]
    message += read(length)
    if first & 0x80:
        reply = json.loads(message)
        if reply.get("id") == 1:
            break
        message = b""
result = reply.get("result", {}).get("result", {})
print(json.dumps(result.get("value", result.get("description"))))
