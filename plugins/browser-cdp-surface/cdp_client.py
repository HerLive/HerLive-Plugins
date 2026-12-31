"""Pure-stdlib Chrome DevTools Protocol (CDP) HTTP + RFC 6455 WebSocket client.

Zero external dependencies (Python 3.11+ standard library only). Connects directly to a
Chromium remote debugging endpoint over raw TCP sockets (bypassing system HTTP proxies)
and speaks framed RFC 6455 WebSocket JSON-RPC for CDP commands.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import struct
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any

WS_MAGIC_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_WS_HEADER_BYTES = 64 * 1024
MAX_WS_MESSAGE_BYTES = 32 * 1024 * 1024

_HOSTNAME_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
_JPEG_SOF_MARKERS = frozenset(
    {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}
)


class CdpError(RuntimeError):
    """Error returned by a CDP target or protocol violation."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        method: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.method = method


class CdpConnectionError(CdpError):
    """Raised when the CDP HTTP/WebSocket endpoint cannot be reached or drops."""


@dataclass(frozen=True)
class CdpTarget:
    """Single inspectable Chromium target returned by `/json/list`."""

    target_id: str
    title: str
    url: str
    ws_url: str
    target_type: str = "page"


def validate_cdp_host(raw: str | None) -> str:
    """Validate and normalize a CDP host (loopback IP, LAN IP, or RFC 1123 hostname)."""
    if raw is None:
        return "127.0.0.1"
    cleaned = str(raw).strip()
    if not cleaned:
        return "127.0.0.1"
    if len(cleaned) > 253 or any(ord(ch) < 33 or ch in "/\\?#@;" for ch in cleaned):
        raise ValueError(f"Invalid CDP host: {raw!r}")

    unbracketed = cleaned[1:-1] if cleaned.startswith("[") and cleaned.endswith("]") else cleaned
    try:
        return str(ipaddress.ip_address(unbracketed))
    except ValueError:
        pass

    if ":" in cleaned or not _HOSTNAME_RE.match(cleaned):
        raise ValueError(f"Invalid CDP host: {raw!r}")
    return cleaned


def validate_cdp_port(raw: Any, *, default: int = 9222) -> int:
    """Validate a CDP TCP port in `1024..65535`."""
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise TypeError(f"Invalid CDP port: {raw!r}")
    try:
        port = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid CDP port: {raw!r}") from exc
    if not (1024 <= port <= 65535):
        raise ValueError(f"CDP port must be in 1024..65535, got {port}")
    return port


def format_host_for_url(host: str) -> str:
    """Wrap raw IPv6 addresses in brackets for `Host:` headers and URLs."""
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def detect_image_dimensions(raw: bytes) -> tuple[int, int, str] | None:
    """Extract `(width, height, mime)` from raw PNG, JPEG, or WebP bytes using stdlib only."""
    if len(raw) >= 24 and raw.startswith(b"\x89PNG\r\n\x1a\n") and raw[12:16] == b"IHDR":
        width, height = struct.unpack(">II", raw[16:24])
        if width > 0 and height > 0:
            return int(width), int(height), "image/png"

    if len(raw) >= 4 and raw[:2] == b"\xff\xd8":
        pos = 2
        total = len(raw)
        while pos + 4 <= total:
            while pos < total and raw[pos] != 0xFF:
                pos += 1
            while pos < total and raw[pos] == 0xFF:
                pos += 1
            if pos >= total:
                break
            marker = raw[pos]
            pos += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if pos + 2 > total:
                break
            seg_len = struct.unpack(">H", raw[pos : pos + 2])[0]
            if seg_len < 2 or pos + seg_len > total:
                break
            if marker in _JPEG_SOF_MARKERS and seg_len >= 7:
                height, width = struct.unpack(">HH", raw[pos + 3 : pos + 7])
                if width > 0 and height > 0:
                    return int(width), int(height), "image/jpeg"
                break
            pos += seg_len

    if len(raw) >= 30 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        chunk = raw[12:16]
        if chunk == b"VP8X" and len(raw) >= 30:
            width = int.from_bytes(raw[24:27], "little") + 1
            height = int.from_bytes(raw[27:30], "little") + 1
            return width, height, "image/webp"
        if chunk == b"VP8 " and len(raw) >= 30 and raw[23:26] == b"\x9d\x01\x2a":
            width = struct.unpack("<H", raw[26:28])[0] & 0x3FFF
            height = struct.unpack("<H", raw[28:30])[0] & 0x3FFF
            if width > 0 and height > 0:
                return width, height, "image/webp"
        if chunk == b"VP8L" and len(raw) >= 25 and raw[20] == 0x2F:
            bits = struct.unpack("<I", raw[21:25])[0]
            width = (bits & 0x3FFF) + 1
            height = ((bits >> 14) & 0x3FFF) + 1
            return width, height, "image/webp"

    return None


def _xor_mask(data: bytes, mask: bytes) -> bytes:
    """Apply an RFC 6455 4-byte XOR mask at C big-integer speed."""
    size = len(data)
    if size == 0:
        return b""
    repeated = (mask * ((size // 4) + 1))[:size]
    return (int.from_bytes(data, "big") ^ int.from_bytes(repeated, "big")).to_bytes(size, "big")


class WebSocketClient:
    """Complete RFC 6455 client over stdlib TCP/TLS sockets."""

    def __init__(self, ws_url: str, *, timeout_s: float = 8.0) -> None:
        self.ws_url = ws_url
        self.timeout_s = max(0.2, float(timeout_s))
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._closed = True

    @property
    def is_open(self) -> bool:
        return self._sock is not None and not self._closed

    def connect(self) -> None:
        """Open TCP socket and perform RFC 6455 HTTP/1.1 Upgrade handshake."""
        parsed = urllib.parse.urlsplit(self.ws_url)
        scheme = parsed.scheme.lower()
        if scheme not in ("ws", "wss"):
            raise CdpConnectionError(f"Unsupported WebSocket scheme in {self.ws_url!r}")
        host = parsed.hostname
        if not host:
            raise CdpConnectionError(f"Missing host in WebSocket URL: {self.ws_url!r}")
        port = parsed.port or (443 if scheme == "wss" else 80)
        resource = parsed.path or "/"
        if parsed.query:
            resource = f"{resource}?{parsed.query}"

        try:
            raw_sock = socket.create_connection((host, port), timeout=self.timeout_s)
            raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock: socket.socket = raw_sock
            if scheme == "wss":
                ctx = ssl.create_default_context()
                sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        except OSError as exc:
            raise CdpConnectionError(
                f"WebSocket TCP connect failed ({host}:{port}): {exc}"
            ) from exc

        self._sock = sock
        self._buf.clear()
        self._closed = False

        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((ws_key + WS_MAGIC_GUID).encode("ascii")).digest()
        ).decode("ascii")

        host_hdr = format_host_for_url(host)
        if (scheme == "ws" and port != 80) or (scheme == "wss" and port != 443):
            host_hdr = f"{host_hdr}:{port}"

        handshake = (
            f"GET {resource} HTTP/1.1\r\n"
            f"Host: {host_hdr}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        ).encode("ascii")

        try:
            sock.settimeout(self.timeout_s)
            sock.sendall(handshake)
            self._verify_handshake(expected_accept, deadline=time.monotonic() + self.timeout_s)
        except BaseException:
            self._force_close()
            raise

    def _verify_handshake(self, expected_accept: str, *, deadline: float) -> None:
        assert self._sock is not None
        while b"\r\n\r\n" not in self._buf:
            if len(self._buf) > MAX_WS_HEADER_BYTES:
                raise CdpConnectionError("WebSocket handshake response headers exceed limit")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CdpConnectionError("Timed out waiting for WebSocket handshake response")
            self._sock.settimeout(remaining)
            try:
                chunk = self._sock.recv(4096)
            except OSError as exc:
                raise CdpConnectionError(f"WebSocket handshake read failed: {exc}") from exc
            if not chunk:
                raise CdpConnectionError("Remote endpoint closed connection during handshake")
            self._buf.extend(chunk)

        sep_idx = self._buf.index(b"\r\n\r\n")
        header_bytes = bytes(self._buf[:sep_idx])
        # Preserve any WebSocket frame bytes that arrived in the same TCP segment as HTTP 101.
        del self._buf[: sep_idx + 4]

        lines = header_bytes.decode("iso-8859-1", errors="replace").split("\r\n")
        if not lines:
            raise CdpConnectionError("Empty WebSocket handshake response")
        status_parts = lines[0].split(" ", 2)
        if len(status_parts) < 2 or status_parts[1] != "101":
            raise CdpConnectionError(f"WebSocket upgrade rejected: {lines[0]!r}")

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

        if "websocket" not in headers.get("upgrade", "").lower():
            raise CdpConnectionError("WebSocket handshake missing 'Upgrade: websocket'")
        if "upgrade" not in headers.get("connection", "").lower():
            raise CdpConnectionError("WebSocket handshake missing 'Connection: Upgrade'")
        actual_accept = headers.get("sec-websocket-accept", "")
        if not hmac.compare_digest(actual_accept, expected_accept):
            raise CdpConnectionError(
                f"WebSocket Sec-WebSocket-Accept mismatch: got {actual_accept!r}"
            )

    def _recv_exact(self, count: int, *, deadline: float) -> bytes:
        assert self._sock is not None
        while len(self._buf) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out reading from CDP WebSocket")
            self._sock.settimeout(remaining)
            try:
                chunk = self._sock.recv(max(4096, count - len(self._buf)))
            except (TimeoutError, socket.timeout) as exc:  # noqa: UP041
                raise TimeoutError(str(exc)) from exc
            except OSError as exc:
                self._force_close()
                raise CdpConnectionError(f"CDP WebSocket read error: {exc}") from exc
            if not chunk:
                self._force_close()
                raise CdpConnectionError("CDP WebSocket closed unexpectedly")
            self._buf.extend(chunk)
        out = bytes(self._buf[:count])
        del self._buf[:count]
        return out

    def _send_frame(self, opcode: int, payload: bytes = b"", *, fin: bool = True) -> None:
        if not self.is_open or self._sock is None:
            raise CdpConnectionError("CDP WebSocket is not connected")
        first_byte = (0x80 if fin else 0x00) | (opcode & 0x0F)
        length = len(payload)
        if length < 126:
            header = struct.pack("!BB", first_byte, 0x80 | length)
        elif length <= 0xFFFF:
            header = struct.pack("!BBH", first_byte, 0x80 | 126, length)
        else:
            header = struct.pack("!BBQ", first_byte, 0x80 | 127, length)
        mask_key = os.urandom(4)
        masked_payload = _xor_mask(payload, mask_key)
        try:
            self._sock.settimeout(self.timeout_s)
            self._sock.sendall(header + mask_key + masked_payload)
        except OSError as exc:
            self._force_close()
            raise CdpConnectionError(f"CDP WebSocket send error: {exc}") from exc

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"), fin=True)

    def send_binary(self, data: bytes) -> None:
        self._send_frame(0x2, data, fin=True)

    def send_ping(self, payload: bytes = b"") -> None:
        self._send_frame(0x9, payload[:125], fin=True)

    def recv_message(self, *, timeout_s: float | None = None) -> str | bytes:
        """Read one complete (possibly fragmented) WebSocket data message."""
        if not self.is_open or self._sock is None:
            raise CdpConnectionError("CDP WebSocket is not connected")
        eff_timeout = self.timeout_s if timeout_s is None else max(0.05, timeout_s)
        deadline = time.monotonic() + eff_timeout
        data_opcode: int | None = None
        fragments = bytearray()

        while True:
            b0, b1 = self._recv_exact(2, deadline=deadline)
            fin = bool(b0 & 0x80)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            payload_len = b1 & 0x7F
            if payload_len == 126:
                payload_len = struct.unpack("!H", self._recv_exact(2, deadline=deadline))[0]
            elif payload_len == 127:
                payload_len = struct.unpack("!Q", self._recv_exact(8, deadline=deadline))[0]

            if len(fragments) + payload_len > MAX_WS_MESSAGE_BYTES:
                self._force_close()
                raise CdpConnectionError("CDP WebSocket message exceeded size limit")

            mask_key = self._recv_exact(4, deadline=deadline) if masked else b""
            payload = self._recv_exact(payload_len, deadline=deadline) if payload_len else b""
            if masked and payload:
                payload = _xor_mask(payload, mask_key)

            # Control frames may arrive interleaved inside fragmented messages (RFC 6455 §5.5).
            if opcode >= 0x8:
                if not fin or payload_len > 125:
                    self._force_close()
                    raise CdpConnectionError("Malformed WebSocket control frame")
                if opcode == 0x9:  # Ping -> immediate Pong with identical payload
                    self._send_frame(0xA, payload, fin=True)
                    continue
                if opcode == 0xA:  # Unsolicited Pong
                    continue
                if opcode == 0x8:  # Close
                    with contextlib.suppress(Exception):
                        self._send_frame(0x8, payload[:2], fin=True)
                    self._force_close()
                    raise CdpConnectionError("CDP WebSocket closed by remote endpoint")
                self._force_close()
                raise CdpConnectionError(f"Unsupported WebSocket control opcode: 0x{opcode:x}")

            if opcode in (0x1, 0x2):
                if data_opcode is not None:
                    self._force_close()
                    raise CdpConnectionError("Unexpected new data frame inside fragmented message")
                data_opcode = opcode
                fragments.extend(payload)
            elif opcode == 0x0:
                if data_opcode is None:
                    self._force_close()
                    raise CdpConnectionError("Unexpected continuation frame without initial frame")
                fragments.extend(payload)
            else:
                self._force_close()
                raise CdpConnectionError(f"Unsupported WebSocket data opcode: 0x{opcode:x}")

            if fin:
                raw_msg = bytes(fragments)
                if data_opcode == 0x1:
                    return raw_msg.decode("utf-8", errors="replace")
                return raw_msg

    def close(self) -> None:
        if self.is_open:
            with contextlib.suppress(Exception):
                self._send_frame(0x8, struct.pack("!H", 1000), fin=True)
        self._force_close()

    def _force_close(self) -> None:
        self._closed = True
        sock, self._sock = self._sock, None
        self._buf.clear()
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                sock.close()


class CdpClient:
    """High-level CDP discovery + command client backed by stdlib HTTP and `WebSocketClient`."""

    def __init__(
        self, host: str = "127.0.0.1", port: int = 9222, *, timeout_s: float = 8.0
    ) -> None:
        self.host = validate_cdp_host(host)
        self.port = validate_cdp_port(port)
        self.timeout_s = max(0.5, float(timeout_s))
        self._ws: WebSocketClient | None = None
        self._target: CdpTarget | None = None
        self._cmd_id = 0

    @property
    def target(self) -> CdpTarget | None:
        return self._target

    @property
    def is_connected(self) -> bool:
        return self._ws is not None and self._ws.is_open and self._target is not None

    def _http_request(
        self, method: str, path: str, *, timeout_s: float | None = None
    ) -> tuple[int, bytes]:
        eff_timeout = self.timeout_s if timeout_s is None else max(0.2, timeout_s)
        conn = http.client.HTTPConnection(self.host, self.port, timeout=eff_timeout)
        try:
            conn.request(method, path, headers={"Accept": "application/json"})
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, body
        except (OSError, http.client.HTTPException, TimeoutError) as exc:
            raise CdpConnectionError(
                f"Cannot reach Chrome CDP at http://{format_host_for_url(self.host)}:{self.port}"
                f"{path}: {exc}"
            ) from exc
        finally:
            with contextlib.suppress(Exception):
                conn.close()

    def _parse_target(self, item: dict[str, Any]) -> CdpTarget | None:
        tid = str(item.get("id") or "").strip()
        if not tid:
            return None
        ws_url = str(item.get("webSocketDebuggerUrl") or "").strip()
        if not ws_url:
            ws_url = f"ws://{format_host_for_url(self.host)}:{self.port}/devtools/page/{tid}"
        return CdpTarget(
            target_id=tid,
            title=str(item.get("title") or "").strip(),
            url=str(item.get("url") or "").strip(),
            ws_url=ws_url,
            target_type=str(item.get("type") or "page").strip(),
        )

    def list_targets(self) -> list[CdpTarget]:
        """Return all `type == 'page'` targets exposed by `/json/list`."""
        status, body = self._http_request("GET", "/json/list")
        if status != 200:
            raise CdpConnectionError(f"CDP /json/list returned HTTP {status}")
        try:
            raw_list = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise CdpConnectionError(f"Invalid JSON from CDP /json/list: {exc}") from exc
        if not isinstance(raw_list, list):
            raise CdpConnectionError("CDP /json/list did not return a JSON array")

        targets: list[CdpTarget] = []
        for entry in raw_list:
            if not isinstance(entry, dict) or entry.get("type") != "page":
                continue
            parsed = self._parse_target(entry)
            if parsed is not None:
                targets.append(parsed)
        return targets

    def create_target(self, url: str = "about:blank") -> CdpTarget:
        """Open a fresh browser tab via `/json/new` (PUT first for Chrome 111+, GET fallback)."""
        encoded = urllib.parse.quote(url, safe=":/?&=%#+-_.")
        path = f"/json/new?{encoded}" if url else "/json/new"
        status, body = self._http_request("PUT", path)
        if status == 405:
            status, body = self._http_request("GET", path)
        if status not in (200, 201):
            raise CdpConnectionError(f"CDP /json/new failed with HTTP {status}")
        try:
            raw = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise CdpConnectionError(f"Invalid JSON from CDP /json/new: {exc}") from exc
        if not isinstance(raw, dict):
            raise CdpConnectionError("CDP /json/new returned non-object payload")
        target = self._parse_target(raw)
        if target is None:
            raise CdpConnectionError("CDP /json/new payload missing target id")
        return target

    def select_target(self, url_filter: str = "") -> CdpTarget:
        """Pick the best inspectable browser tab matching `url_filter`, or open one."""
        targets = self.list_targets()
        needle = url_filter.strip().lower()
        if needle:
            for target in targets:
                if needle in target.url.lower() or needle in target.title.lower():
                    return target
            open_urls = ", ".join(t.url or t.title or t.target_id for t in targets[:6]) or "none"
            raise CdpConnectionError(
                f"No open browser tab matches target_url_filter={url_filter!r} (open: {open_urls})"
            )

        for target in targets:
            lower_url = target.url.lower()
            if lower_url.startswith(("http://", "https://")):
                return target
        if targets:
            return targets[0]
        return self.create_target("about:blank")

    def connect(self, target: CdpTarget) -> None:
        """Attach WebSocket session to `target`."""
        self.disconnect()
        ws = WebSocketClient(target.ws_url, timeout_s=self.timeout_s)
        ws.connect()
        self._ws = ws
        self._target = target

    def ensure_connected(self, url_filter: str = "") -> CdpTarget:
        """Lazily discover and attach to a page target if not already connected."""
        if self.is_connected and self._target is not None:
            return self._target
        target = self.select_target(url_filter=url_filter)
        self.connect(target)
        return target

    def activate_target(self, target_id: str) -> None:
        """Best-effort focus of `target_id` via CDP command and `/json/activate/<id>`."""
        if self.is_connected:
            with contextlib.suppress(CdpError, TimeoutError):
                self.call("Target.activateTarget", {"targetId": target_id}, timeout_s=2.0)
        encoded = urllib.parse.quote(target_id, safe="")
        with contextlib.suppress(CdpConnectionError):
            self._http_request("GET", f"/json/activate/{encoded}", timeout_s=2.0)

    def switch_target(self, target: CdpTarget) -> None:
        """Activate `target` and move the active CDP WebSocket session to it."""
        self.activate_target(target.target_id)
        self.connect(target)

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Send a CDP command and await its matching reply, skipping unsolicited events."""
        if not self.is_connected or self._ws is None:
            raise CdpConnectionError("Not connected to any CDP target")
        self._cmd_id += 1
        cmd_id = self._cmd_id
        payload = json.dumps(
            {"id": cmd_id, "method": method, "params": params or {}},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        self._ws.send_text(payload)

        deadline = time.monotonic() + (self.timeout_s if timeout_s is None else max(0.1, timeout_s))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CdpConnectionError(f"Timed out waiting for CDP response to {method}")
            try:
                raw_msg = self._ws.recv_message(timeout_s=remaining)
            except TimeoutError as exc:
                raise CdpConnectionError(
                    f"Timed out waiting for CDP response to {method}"
                ) from exc
            if isinstance(raw_msg, bytes):
                continue
            try:
                msg = json.loads(raw_msg)
            except ValueError:
                continue
            if not isinstance(msg, dict) or msg.get("id") != cmd_id:
                continue
            err = msg.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err)
                code = err.get("code")
                raise CdpError(
                    f"CDP {method} failed: {detail}",
                    code=int(code) if isinstance(code, int) else None,
                    method=method,
                )
            result = msg.get("result")
            return result if isinstance(result, dict) else {}

    def disconnect(self) -> None:
        ws, self._ws = self._ws, None
        self._target = None
        if ws is not None:
            ws.close()
