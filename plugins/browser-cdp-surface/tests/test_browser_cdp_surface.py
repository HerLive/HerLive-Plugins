"""End-to-end tests for `herlive.browser-cdp-surface` against a real local Mock CDP Server."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import socket
import socketserver
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

PLUGIN_DIR = Path(__file__).resolve().parents[1]
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from cdp_client import (  # noqa: E402
    WS_MAGIC_GUID,
    CdpClient,
    WebSocketClient,
    detect_image_dimensions,
    validate_cdp_host,
    validate_cdp_port,
)

# Valid 16x10 synthetic solid-color JPEG (zero real desktop pixels).
SYNTHETIC_JPEG_16X10_B64 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAYEBQYFBAYGBQYHBwYIChAKCgkJChQODwwQFxQYGBcUFhYaHSUfGhsjHBYW"
    "ICwgIyYnKSopGR8tMC0oMCUoKSj/2wBDAQcHBwoIChMKChMoGhYaKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgo"
    "KCgoKCgoKCgoKCgoKCgoKCgoKCj/wAARCAAKABADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcI"
    "CQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRol"
    "JicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ip"
    "qrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAA"
    "AAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLR"
    "ChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaX"
    "mJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEA"
    "PwDCooor0zwj/9k="
)

# Valid 1x1 synthetic PNG (zero real desktop pixels).
SYNTHETIC_PNG_1X1_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a8n8AAAAASUVORK5CYII="
)


def _free_closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _ws_server_frame(opcode: int, payload: bytes, *, fin: bool = True) -> bytes:
    """Encode an unmasked server->client RFC 6455 frame."""
    b0 = (0x80 if fin else 0x00) | (opcode & 0x0F)
    length = len(payload)
    if length < 126:
        header = struct.pack("!BB", b0, length)
    elif length <= 0xFFFF:
        header = struct.pack("!BBH", b0, 126, length)
    else:
        header = struct.pack("!BBQ", b0, 127, length)
    return header + payload


def _read_exact(sock: socket.socket, buf: bytearray, count: int) -> bytes:
    while len(buf) < count:
        chunk = sock.recv(max(4096, count - len(buf)))
        if not chunk:
            raise EOFError("Socket closed")
        buf.extend(chunk)
    out = bytes(buf[:count])
    del buf[:count]
    return out


class MockCdpServer:
    """Real loopback HTTP + RFC 6455 WebSocket CDP server for deterministic integration tests."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.commands: list[tuple[str, str, dict[str, Any]]] = []
        self.activated_http: list[str] = []
        self.pongs_received: list[bytes] = []
        self.emit_unsolicited_event = True
        self.fragment_next_reply = False
        self.tabs: dict[str, dict[str, Any]] = {
            "tab-1": {
                "id": "tab-1",
                "type": "page",
                "title": "HerLive Docs",
                "url": "https://docs.herlive.app",
                "width": 1280,
                "height": 800,
                "targets": [
                    {
                        "role": "link",
                        "label": "Quickstart",
                        "nx": 500,
                        "ny": 250,
                        "box": [450, 230, 550, 270],
                    },
                    {
                        "role": "textbox",
                        "label": "Search docs",
                        "nx": 500,
                        "ny": 125,
                        "box": [350, 100, 650, 150],
                    },
                ],
            },
            "tab-2": {
                "id": "tab-2",
                "type": "page",
                "title": "GitHub",
                "url": "https://github.com/HerLive",
                "width": 1280,
                "height": 800,
                "targets": [
                    {
                        "role": "button",
                        "label": "Star",
                        "nx": 850,
                        "ny": 160,
                        "box": [820, 140, 880, 180],
                    }
                ],
            },
        }
        self._server = self._make_tcp_server()
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def _make_tcp_server(self) -> socketserver.ThreadingTCPServer:
        parent = self

        class _Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        class _Handler(socketserver.BaseRequestHandler):
            def handle(self) -> None:
                parent._handle_connection(self.request)

        return _Server(("127.0.0.1", 0), _Handler)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=3.0)

    def _handle_connection(self, sock: socket.socket) -> None:
        sock.settimeout(5.0)
        buf = bytearray()
        try:
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    return
                buf.extend(chunk)
        except OSError:
            return

        sep = buf.index(b"\r\n\r\n")
        raw_head = bytes(buf[:sep]).decode("iso-8859-1", errors="replace")
        del buf[: sep + 4]
        lines = raw_head.split("\r\n")
        if not lines:
            return
        parts = lines[0].split(" ")
        if len(parts) < 2:
            return
        method, path = parts[0].upper(), parts[1]
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        if headers.get("upgrade", "").lower() == "websocket":
            self._handle_websocket(sock, buf, path, headers)
            return
        self._handle_http(sock, method, path)

    def _send_http(self, sock: socket.socket, status: str, body: bytes, ctype: str) -> None:
        resp = (
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: {ctype}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii") + body
        sock.sendall(resp)

    def _handle_http(self, sock: socket.socket, method: str, path: str) -> None:
        parsed = urllib.parse.urlsplit(path)
        if parsed.path == "/json/list":
            with self.lock:
                payload: list[dict[str, Any]] = [
                    {
                        "id": "sw-1",
                        "type": "service_worker",
                        "title": "SW",
                        "url": "https://docs.herlive.app/sw.js",
                    }
                ]
                for tab in self.tabs.values():
                    payload.append(
                        {
                            "id": tab["id"],
                            "type": "page",
                            "title": tab["title"],
                            "url": tab["url"],
                            "webSocketDebuggerUrl": (
                                f"ws://127.0.0.1:{self.port}/devtools/page/{tab['id']}"
                            ),
                        }
                    )
            self._send_http(sock, "200 OK", json.dumps(payload).encode("utf-8"), "application/json")
            return

        if parsed.path.startswith("/json/activate/"):
            tid = urllib.parse.unquote(parsed.path.removeprefix("/json/activate/"))
            with self.lock:
                self.activated_http.append(tid)
            self._send_http(sock, "200 OK", b"Target activated", "text/plain")
            return

        if parsed.path == "/json/new":
            url = urllib.parse.unquote(parsed.query) or "about:blank"
            with self.lock:
                tid = f"tab-{len(self.tabs) + 1}"
                tab = {
                    "id": tid,
                    "type": "page",
                    "title": "New Tab",
                    "url": url,
                    "width": 1280,
                    "height": 800,
                    "targets": [],
                }
                self.tabs[tid] = tab
            body = json.dumps(
                {
                    "id": tid,
                    "type": "page",
                    "title": "New Tab",
                    "url": url,
                    "webSocketDebuggerUrl": f"ws://127.0.0.1:{self.port}/devtools/page/{tid}",
                }
            ).encode("utf-8")
            self._send_http(sock, "200 OK", body, "application/json")
            return

        self._send_http(sock, "404 Not Found", b"not found", "text/plain")

    def _handle_websocket(
        self,
        sock: socket.socket,
        buf: bytearray,
        path: str,
        headers: dict[str, str],
    ) -> None:
        ws_key = headers.get("sec-websocket-key", "")
        accept = base64.b64encode(
            hashlib.sha1((ws_key + WS_MAGIC_GUID).encode("ascii")).digest()
        ).decode("ascii")
        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n"
            "\r\n"
        ).encode("ascii")
        sock.sendall(handshake)

        tab_id = path.rsplit("/", 1)[-1]
        while True:
            try:
                b0, b1 = _read_exact(sock, buf, 2)
                opcode = b0 & 0x0F
                masked = bool(b1 & 0x80)
                length = b1 & 0x7F
                if length == 126:
                    length = struct.unpack("!H", _read_exact(sock, buf, 2))[0]
                elif length == 127:
                    length = struct.unpack("!Q", _read_exact(sock, buf, 8))[0]
                # RFC 6455 §5.1 requires all client->server frames to be masked.
                assert masked, "Client WebSocket frame must set MASK bit"
                mask = _read_exact(sock, buf, 4)
                raw = _read_exact(sock, buf, length)
                payload = bytes(raw[i] ^ mask[i & 3] for i in range(length))
            except (EOFError, OSError):
                return

            if opcode == 0x8:  # Close
                with contextlib.suppress(OSError):
                    sock.sendall(_ws_server_frame(0x8, payload[:2]))
                return
            if opcode == 0x9:  # Ping
                sock.sendall(_ws_server_frame(0xA, payload))
                continue
            if opcode == 0xA:  # Pong
                with self.lock:
                    self.pongs_received.append(payload)
                continue
            if opcode != 0x1:
                continue

            req = json.loads(payload.decode("utf-8"))
            cmd_id = req["id"]
            method = req["method"]
            params = req.get("params") or {}

            with self.lock:
                self.commands.append((tab_id, method, params))
                emit_event = self.emit_unsolicited_event
                fragment = self.fragment_next_reply
                if fragment:
                    self.fragment_next_reply = False

            if emit_event:
                evt = json.dumps({"method": "Page.lifecycleEvent", "params": {"name": "load"}})
                sock.sendall(_ws_server_frame(0x1, evt.encode("utf-8")))

            result = self._dispatch_cdp(tab_id, method, params)
            reply_bytes = json.dumps({"id": cmd_id, "result": result}).encode("utf-8")

            if fragment and len(reply_bytes) > 12:
                cut1 = len(reply_bytes) // 3
                cut2 = (2 * len(reply_bytes)) // 3
                sock.sendall(_ws_server_frame(0x1, reply_bytes[:cut1], fin=False))
                sock.sendall(_ws_server_frame(0x9, b"hb-ping", fin=True))
                sock.sendall(_ws_server_frame(0x0, reply_bytes[cut1:cut2], fin=False))
                sock.sendall(_ws_server_frame(0x0, reply_bytes[cut2:], fin=True))
            else:
                sock.sendall(_ws_server_frame(0x1, reply_bytes, fin=True))

    def _dispatch_cdp(
        self, tab_id: str, method: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        with self.lock:
            tab = self.tabs.get(tab_id) or next(iter(self.tabs.values()))
            if method == "Runtime.evaluate":
                return {
                    "result": {
                        "type": "object",
                        "value": {
                            "title": tab["title"],
                            "url": tab["url"],
                            "width": tab["width"],
                            "height": tab["height"],
                            "targets": list(tab["targets"]),
                        },
                    }
                }
            if method == "Page.captureScreenshot":
                return {"data": SYNTHETIC_JPEG_16X10_B64}
            if method == "Page.navigate":
                tab["url"] = str(params.get("url") or tab["url"])
                return {"frameId": "F-NAV-1"}
            if method == "Echo.largePayload":
                size = int(params.get("size", 70_000))
                return {"blob": "x" * size}
            return {}


class _StdioRpcHarness:
    """Minimal stdio JSON-RPC 2.0 test client driving `surface.py`."""

    def __init__(self) -> None:
        self.proc = subprocess.Popen(
            [sys.executable, "surface.py"],
            cwd=str(PLUGIN_DIR),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._seq = 0

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self._seq += 1
        req_id = self._seq
        wire = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        self.proc.stdin.write(wire + "\n")
        self.proc.stdin.flush()
        line = self.proc.stdout.readline()
        assert line, f"surface.py closed stdout during {method}"
        msg = json.loads(line)
        assert msg.get("id") == req_id
        assert "error" not in msg, f"Unexpected RPC error: {msg['error']}"
        return msg["result"]

    def close(self) -> int:
        try:
            if self.proc.poll() is None:
                with contextlib.suppress(Exception):
                    self.call("shutdown", {})
                if self.proc.stdin is not None and not self.proc.stdin.closed:
                    self.proc.stdin.close()
                return self.proc.wait(timeout=5)
            return int(self.proc.returncode or 0)
        finally:
            if self.proc.poll() is None:
                self.proc.kill()
                self.proc.wait(timeout=2)


def test_host_port_validation_and_image_dimensions() -> None:
    assert validate_cdp_host(None) == "127.0.0.1"
    assert validate_cdp_host("127.0.0.1") == "127.0.0.1"
    assert validate_cdp_host("192.168.1.42") == "192.168.1.42"
    assert validate_cdp_host("::1") == "::1"
    assert validate_cdp_host("chrome.local") == "chrome.local"

    for bad_host in ("http://127.0.0.1", "127.0.0.1/json", "bad host", "a:9222"):
        with pytest.raises(ValueError):
            validate_cdp_host(bad_host)

    assert validate_cdp_port(9222) == 9222
    for bad_port in (80, 70000, True, "abc"):
        with pytest.raises((TypeError, ValueError)):
            validate_cdp_port(bad_port)

    jpeg_bytes = base64.b64decode(SYNTHETIC_JPEG_16X10_B64)
    assert detect_image_dimensions(jpeg_bytes) == (16, 10, "image/jpeg")

    png_bytes = base64.b64decode(SYNTHETIC_PNG_1X1_B64)
    assert detect_image_dimensions(png_bytes) == (1, 1, "image/png")


def test_rfc6455_websocket_fragmentation_ping_pong_and_extended_lengths() -> None:
    server = MockCdpServer()
    server.start()
    client = CdpClient("127.0.0.1", server.port, timeout_s=4.0)
    try:
        targets = client.list_targets()
        assert [t.target_id for t in targets] == ["tab-1", "tab-2"]

        client.connect(targets[0])

        # 1. Fragmented response with interleaved Ping frame -> auto Pong.
        server.fragment_next_reply = True
        eval_res = client.call("Runtime.evaluate", {"expression": "1+1"})
        assert eval_res["result"]["value"]["title"] == "HerLive Docs"

        # Allow brief moment for server thread to read Pong frame on next exchange.
        # 2. 16-bit extended payload length (>126 bytes) and 64-bit length (>65535 bytes).
        med = client.call("Echo.largePayload", {"size": 2_048})
        assert len(med["blob"]) == 2_048

        large = client.call("Echo.largePayload", {"size": 70_000})
        assert len(large["blob"]) == 70_000

        # Also test sending a client->server masked frame exceeding 126 bytes.
        ws = WebSocketClient(targets[0].ws_url, timeout_s=4.0)
        ws.connect()
        try:
            ws.send_text(
                json.dumps(
                    {"id": 99, "method": "Input.insertText", "params": {"text": "a" * 300}}
                )
            )
            # Skip unsolicited event until id==99 arrives.
            deadline = time.monotonic() + 3.0
            got_reply = False
            while time.monotonic() < deadline:
                msg = json.loads(str(ws.recv_message(timeout_s=2.0)))
                if msg.get("id") == 99:
                    got_reply = True
                    break
            assert got_reply
        finally:
            ws.close()

        with server.lock:
            assert b"hb-ping" in server.pongs_received
    finally:
        client.disconnect()
        server.stop()


def test_surface_stdio_full_cdp_lifecycle() -> None:
    server = MockCdpServer()
    server.start()
    harness = _StdioRpcHarness()
    try:
        # 1. Initialize
        init_res = harness.call(
            "initialize",
            {
                "protocol_version": 1,
                "surface_id": "browser-cdp",
                "locale": "en",
                "settings": {
                    "cdp_host": "127.0.0.1",
                    "cdp_port": server.port,
                    "viewport_width": 1280,
                    "viewport_height": 800,
                    "image_quality": 85,
                },
            },
        )
        assert init_res["environment"]["platform"] == "browser"
        assert init_res["environment"]["os_label"] == "Chromium (CDP)"
        assert init_res["environment"]["supports_menu_bar"] is False
        assert init_res["capabilities"]["surface"] == "browser"
        assert init_res["capabilities"]["supports_windows"] is True
        assert init_res["capabilities"]["supports_ax"] is False

        # 2. Observe with real base64 JPEG frame + normalized DOM targets + other tab [w0]
        obs = harness.call("observe", {"include_frame": True})
        assert obs["fg_label"] == "HerLive Docs — https://docs.herlive.app"
        assert obs["frame_mime"] == "image/jpeg"
        assert obs["frame_width"] == 16
        assert obs["frame_height"] == 10
        assert base64.b64decode(obs["frame_b64"]) == base64.b64decode(SYNTHETIC_JPEG_16X10_B64)
        targets = obs["view"]["targets"]
        assert any("[link] Quickstart @(500, 250)" in t for t in targets)
        assert any("[w0] GitHub — https://github.com/HerLive" in t for t in targets)

        # 3. Click: exact coordinate scaling at=[500, 250] -> (640, 200) on 1280x800
        with server.lock:
            server.commands.clear()
        click_res = harness.call(
            "execute",
            {"order": {"op": "click", "args": {"at": [500, 250], "button": "left", "clicks": 1}}},
        )
        assert click_res["status"] == "verified"
        with server.lock:
            mouse_events = [p for _, m, p in server.commands if m == "Input.dispatchMouseEvent"]
        assert [e["type"] for e in mouse_events] == ["mouseMoved", "mousePressed", "mouseReleased"]
        assert all(e["x"] == 640 and e["y"] == 200 for e in mouse_events)
        assert mouse_events[1]["clickCount"] == 1

        # 4. Double right-click
        with server.lock:
            server.commands.clear()
        dbl_res = harness.call(
            "execute",
            {"order": {"op": "click", "args": {"at": [100, 100], "button": "right", "clicks": 2}}},
        )
        assert dbl_res["status"] == "verified"
        with server.lock:
            dbl_events = [p for _, m, p in server.commands if m == "Input.dispatchMouseEvent"]
        pressed = [e for e in dbl_events if e["type"] == "mousePressed"]
        assert len(pressed) == 2
        assert pressed[0]["button"] == "right" and pressed[1]["clickCount"] == 2

        # 5. Hover -> mouseMoved ONLY (zero press/release)
        with server.lock:
            server.commands.clear()
        hover_res = harness.call(
            "execute",
            {"order": {"op": "click", "args": {"at": [250, 500], "hover": True}}},
        )
        assert hover_res["status"] == "verified"
        with server.lock:
            hover_events = [p for _, m, p in server.commands if m == "Input.dispatchMouseEvent"]
        assert len(hover_events) == 1
        assert hover_events[0]["type"] == "mouseMoved"
        assert (hover_events[0]["x"], hover_events[0]["y"]) == (320, 400)

        # 6. Type with at + replace + submit
        with server.lock:
            server.commands.clear()
        type_res = harness.call(
            "execute",
            {
                "order": {
                    "op": "type",
                    "args": {
                        "at": [500, 125],
                        "text": "HerLive CDP",
                        "replace": True,
                        "submit": True,
                    },
                }
            },
        )
        assert type_res["status"] == "verified"
        with server.lock:
            methods = [m for _, m, _ in server.commands]
            insert_calls = [p for _, m, p in server.commands if m == "Input.insertText"]
            key_calls = [p for _, m, p in server.commands if m == "Input.dispatchKeyEvent"]
        assert "Input.dispatchMouseEvent" in methods
        assert insert_calls == [{"text": "HerLive CDP"}]
        assert any(k["key"] == "Enter" and k["type"] == "keyDown" for k in key_calls)

        # 7. Press shortcuts & navigation keys
        with server.lock:
            server.commands.clear()
        for chord in ("ctrl+l", "cmd+r", "arrowdown", "escape", "tab", "space", "backspace"):
            p_res = harness.call("execute", {"order": {"op": "press", "args": {"keys": chord}}})
            assert p_res["status"] == "verified"
        with server.lock:
            key_downs = [
                p
                for _, m, p in server.commands
                if m == "Input.dispatchKeyEvent" and p["type"] == "keyDown"
            ]
        assert (key_downs[0]["key"], key_downs[0]["modifiers"]) == ("l", 2)
        assert (key_downs[1]["key"], key_downs[1]["modifiers"]) == ("r", 4)
        assert key_downs[2]["key"] == "ArrowDown"
        assert key_downs[3]["key"] == "Escape"
        assert key_downs[4]["key"] == "Tab"
        assert key_downs[5]["key"] == " "
        assert key_downs[6]["key"] == "Backspace"

        # 8. Scroll (mouseWheel)
        with server.lock:
            server.commands.clear()
        scroll_res = harness.call(
            "execute",
            {
                "order": {
                    "op": "scroll",
                    "args": {"direction": "down", "at": [500, 500], "amount": 3},
                }
            },
        )
        assert scroll_res["status"] == "verified"
        with server.lock:
            wheel_events = [p for _, m, p in server.commands if m == "Input.dispatchMouseEvent"]
        assert len(wheel_events) == 1
        assert wheel_events[0]["type"] == "mouseWheel"
        assert (wheel_events[0]["x"], wheel_events[0]["y"]) == (640, 400)
        assert wheel_events[0]["deltaX"] == 0 and wheel_events[0]["deltaY"] == 240

        # 9. Drag (mousePressed -> interpolated mouseMoved -> mouseReleased)
        with server.lock:
            server.commands.clear()
        drag_res = harness.call(
            "execute",
            {"order": {"op": "drag", "args": {"points": [[100, 200], [600, 500]], "steps": 4}}},
        )
        assert drag_res["status"] == "verified"
        with server.lock:
            drag_events = [p for _, m, p in server.commands if m == "Input.dispatchMouseEvent"]
        assert drag_events[0]["type"] == "mouseMoved"
        assert drag_events[1]["type"] == "mousePressed"
        assert (drag_events[1]["x"], drag_events[1]["y"]) == (128, 160)
        mid_moves = [e for e in drag_events[2:-1] if e["type"] == "mouseMoved"]
        assert len(mid_moves) == 4
        assert drag_events[-1]["type"] == "mouseReleased"
        assert (drag_events[-1]["x"], drag_events[-1]["y"]) == (768, 400)

        # 10. open_app(url=...) -> Page.navigate
        with server.lock:
            server.commands.clear()
        nav_res = harness.call(
            "execute",
            {"order": {"op": "open_app", "args": {"name": "Chrome", "url": "https://example.org/demo"}}},
        )
        assert nav_res["status"] == "verified"
        with server.lock:
            nav_calls = [p for _, m, p in server.commands if m == "Page.navigate"]
        assert nav_calls == [{"url": "https://example.org/demo"}]

        # 11. switch_window by title substring -> activates & reconnects to tab-2
        with server.lock:
            server.commands.clear()
        sw_res = harness.call(
            "execute",
            {"order": {"op": "switch_window", "args": {"target": "GitHub"}}},
        )
        assert sw_res["status"] == "verified"
        assert "GitHub" in sw_res["evidence"]
        with server.lock:
            assert any(
                m == "Target.activateTarget" and p.get("targetId") == "tab-2"
                for _, m, p in server.commands
            )
            assert "tab-2" in server.activated_http

        obs_tab2 = harness.call("observe", {"include_frame": False})
        assert obs_tab2["fg_label"] == "GitHub — https://github.com/HerLive"
        assert any("[button] Star @(850, 160)" in t for t in obs_tab2["view"]["targets"])
        assert any("[w0] HerLive Docs" in t for t in obs_tab2["view"]["targets"])

        # Switch back via window ref `w0`
        sw_back = harness.call(
            "execute",
            {"order": {"op": "switch_window", "args": {"target": "w0"}}},
        )
        assert sw_back["status"] == "verified"
        obs_back = harness.call("observe", {"include_frame": False})
        assert "HerLive Docs" in obs_back["fg_label"]

        # 12. Clean shutdown
        shut = harness.call("shutdown", {})
        assert shut == {"ok": True}
        assert harness.close() == 0
    finally:
        harness.close()
        server.stop()


def test_surface_disconnected_graceful_guidance() -> None:
    closed_port = _free_closed_port()
    harness = _StdioRpcHarness()
    try:
        # initialize MUST succeed offline without probing Chrome.
        init_res = harness.call(
            "initialize",
            {
                "protocol_version": 1,
                "surface_id": "browser-cdp",
                "settings": {"cdp_host": "127.0.0.1", "cdp_port": closed_port},
            },
        )
        assert init_res["capabilities"]["surface"] == "browser"

        # observe MUST return informative disconnected view without fake screenshot bytes.
        obs = harness.call("observe", {"include_frame": True})
        assert "frame_b64" not in obs
        assert "CDP disconnected" in obs["fg_label"]
        assert any(f"--remote-debugging-port={closed_port}" in t for t in obs["view"]["targets"])

        # execute MUST return clean error receipt with launch hint.
        rec = harness.call(
            "execute",
            {"order": {"op": "click", "args": {"at": [500, 500]}}},
        )
        assert rec["status"] == "error"
        assert rec["delivery"] == "not_sent"
        assert rec["error_code"] == "transport_lost"
        assert f"--remote-debugging-port={closed_port}" in rec["evidence"]

        assert harness.call("shutdown", {}) == {"ok": True}
        assert harness.close() == 0
    finally:
        harness.close()


def test_rpc_surface_provider_integration() -> None:
    """Exercise HerLive's real `RpcSurfaceProvider` when HerLive's server is on PYTHONPATH."""
    try:
        from providers.cua.rpc_surface import (  # noqa: PLC0415
            RpcSurfaceConfig,
            RpcSurfaceProvider,
        )
    except ImportError:
        pytest.skip("HerLive server package not on PYTHONPATH")

    server = MockCdpServer()
    server.start()

    async def _run() -> None:
        provider = RpcSurfaceProvider(
            config=RpcSurfaceConfig(
                surface_id="browser-cdp",
                command=[sys.executable, "surface.py"],
                cwd=str(PLUGIN_DIR),
                settings={
                    "cdp_host": "127.0.0.1",
                    "cdp_port": server.port,
                    "viewport_width": 1280,
                    "viewport_height": 800,
                },
            )
        )
        await provider.start()
        try:
            assert provider.environment_profile.platform == "browser"
            assert provider.environment_profile.os_label == "Chromium (CDP)"
            assert provider.capabilities.surface == "browser"

            snap = await provider.observe(include_frame=True)
            assert snap["fg_label"] == "HerLive Docs — https://docs.herlive.app"
            assert snap["view"]["desktop"]["frame_id"] == "f1"

            rec = await provider.execute({"op": "click", "args": {"at": [500, 250]}})
            assert rec["status"] == "verified"
            assert rec["delivery"] == "delivered"
        finally:
            await provider.close()

    try:
        asyncio.run(_run())
    finally:
        server.stop()
