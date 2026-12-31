#!/usr/bin/env python3
"""Chrome DevTools Protocol (CDP) `RpcSurfaceProvider` worker for HerLive (stdlib only).

Speaks HerLive's newline-delimited JSON-RPC 2.0 Surface protocol (`initialize`, `observe`,
`execute`, `shutdown`) over stdio so HerLive can inspect and drive a Chrome/Chromium tab
in the background without stealing the user's host mouse or keyboard focus.
"""

from __future__ import annotations

import base64
import json
import re
import sys
import time
from collections.abc import Callable
from typing import Any, TypeVar

from cdp_client import (
    CdpClient,
    CdpConnectionError,
    CdpError,
    CdpTarget,
    detect_image_dimensions,
    format_host_for_url,
    validate_cdp_host,
    validate_cdp_port,
)

_T = TypeVar("_T")

_MODIFIER_BITS: dict[str, int] = {
    "alt": 1,
    "option": 1,
    "ctrl": 2,
    "control": 2,
    "cmd": 4,
    "command": 4,
    "meta": 4,
    "super": 4,
    "win": 4,
    "shift": 8,
}

# Canonical key definitions: alias -> (CDP key, CDP code, windowsVirtualKeyCode, text)
_KEY_DEFS: dict[str, tuple[str, str, int, str]] = {
    "enter": ("Enter", "Enter", 13, "\r"),
    "return": ("Enter", "Enter", 13, "\r"),
    "tab": ("Tab", "Tab", 9, ""),
    "escape": ("Escape", "Escape", 27, ""),
    "esc": ("Escape", "Escape", 27, ""),
    "backspace": ("Backspace", "Backspace", 8, ""),
    "bs": ("Backspace", "Backspace", 8, ""),
    "delete": ("Delete", "Delete", 46, ""),
    "del": ("Delete", "Delete", 46, ""),
    "space": (" ", "Space", 32, " "),
    "spacebar": (" ", "Space", 32, " "),
    "up": ("ArrowUp", "ArrowUp", 38, ""),
    "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
    "down": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "left": ("ArrowLeft", "ArrowLeft", 37, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "right": ("ArrowRight", "ArrowRight", 39, ""),
    "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
    "home": ("Home", "Home", 36, ""),
    "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""),
    "pgup": ("PageUp", "PageUp", 33, ""),
    "pagedown": ("PageDown", "PageDown", 34, ""),
    "pgdn": ("PageDown", "PageDown", 34, ""),
    "insert": ("Insert", "Insert", 45, ""),
    **{f"f{n}": (f"F{n}", f"F{n}", 111 + n, "") for n in range(1, 13)},
}

_PUNCTUATION_KEYS: dict[str, tuple[str, int]] = {
    "-": ("Minus", 189),
    "=": ("Equal", 187),
    "[": ("BracketLeft", 219),
    "]": ("BracketRight", 221),
    "\\": ("Backslash", 220),
    ";": ("Semicolon", 186),
    "'": ("Quote", 222),
    ",": ("Comma", 188),
    ".": ("Period", 190),
    "/": ("Slash", 191),
    "`": ("Backquote", 192),
}

_WINDOW_REF_RE = re.compile(r"^w(0|[1-9][0-9]*)$")
_BARE_DOMAIN_RE = re.compile(r"^[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+(?::\d+)?(?:/.*)?$")

# Runs inside the target page via Runtime.evaluate to gather CSS viewport size and
# visible interactive elements in HerLive's unified 0..1000 coordinate space.
_OBSERVE_JS = r"""
(() => {
  const vw = Math.max(
    0,
    Math.round(window.innerWidth || document.documentElement.clientWidth || 0)
  );
  const vh = Math.max(
    0,
    Math.round(window.innerHeight || document.documentElement.clientHeight || 0)
  );
  const clamp = (v) => Math.max(0, Math.min(1000, Math.round(v)));
  const selector = [
    'a[href]', 'button', 'input:not([type="hidden"])', 'textarea', 'select',
    '[role="button"]', '[role="link"]', '[role="tab"]', '[role="textbox"]',
    '[role="menuitem"]', '[contenteditable="true"]'
  ].join(',');
  const out = [];
  if (vw > 0 && vh > 0) {
    const nodes = document.querySelectorAll(selector);
    for (let i = 0; i < nodes.length && out.length < 28; i++) {
      const el = nodes[i];
      const rect = el.getBoundingClientRect();
      if (!rect || rect.width < 4 || rect.height < 4) continue;
      if (rect.bottom <= 0 || rect.right <= 0 || rect.top >= vh || rect.left >= vw) continue;
      const st = window.getComputedStyle(el);
      if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
      const tag = (el.tagName || '').toLowerCase();
      const role = (el.getAttribute('role') || (tag === 'a' ? 'link' : tag)).toLowerCase();
      const rawLabel = (
        el.getAttribute('aria-label')
        || el.innerText
        || el.getAttribute('placeholder')
        || el.getAttribute('title')
        || el.value
        || el.getAttribute('alt')
        || ''
      ).replace(/\s+/g, ' ').trim().slice(0, 48);
      if (!rawLabel && tag !== 'input' && tag !== 'textarea' && tag !== 'select') continue;
      const nx = clamp(((rect.left + rect.width / 2) / vw) * 1000);
      const ny = clamp(((rect.top + rect.height / 2) / vh) * 1000);
      out.push({
        role,
        label: rawLabel || role,
        nx,
        ny,
        box: [
          clamp((rect.left / vw) * 1000),
          clamp((rect.top / vh) * 1000),
          clamp((rect.right / vw) * 1000),
          clamp((rect.bottom / vh) * 1000),
        ],
      });
    }
  }
  return {
    title: String(document.title || ''),
    url: String(location.href || ''),
    width: vw,
    height: vh,
    targets: out,
  };
})()
""".strip()


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clamp_int(value: Any, lo: int, hi: int, default: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        parsed = round(float(value))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, parsed))


def _resolve_modifiers(modifiers: Any) -> int:
    if not isinstance(modifiers, list):
        return 0
    mask = 0
    for item in modifiers:
        mask |= _MODIFIER_BITS.get(str(item or "").strip().lower(), 0)
    return mask


def _parse_key_chord(raw_keys: str) -> tuple[str, str, int, str, int]:
    """Parse a key or `+`-joined chord into `(key, code, vk_code, text, modifiers_mask)`."""
    cleaned = raw_keys.strip()
    if not cleaned:
        raise ValueError("Key string must not be empty")

    if cleaned == "+":
        tokens = ["+"]
    else:
        tokens = [tok.strip() for tok in cleaned.split("+") if tok.strip()]
        if cleaned.endswith("++"):
            tokens.append("+")
    if not tokens:
        raise ValueError(f"Invalid key chord: {raw_keys!r}")

    mod_mask = 0
    primary = tokens[-1]
    for mod in tokens[:-1]:
        bit = _MODIFIER_BITS.get(mod.lower())
        if bit is None:
            raise ValueError(f"Unknown modifier {mod!r} in key chord {raw_keys!r}")
        mod_mask |= bit

    lower = primary.lower()
    if lower in _KEY_DEFS:
        key, code, vk, text = _KEY_DEFS[lower]
        return key, code, vk, text, mod_mask

    if len(primary) == 1:
        ch = primary
        if "a" <= ch.lower() <= "z":
            upper = ch.upper()
            emit_key = upper if (mod_mask & 8) else ch.lower()
            text = "" if (mod_mask & (1 | 2 | 4)) else emit_key
            return emit_key, f"Key{upper}", ord(upper), text, mod_mask
        if "0" <= ch <= "9":
            text = "" if (mod_mask & (1 | 2 | 4)) else ch
            return ch, f"Digit{ch}", ord(ch), text, mod_mask
        if ch in _PUNCTUATION_KEYS:
            code, vk = _PUNCTUATION_KEYS[ch]
            text = "" if (mod_mask & (1 | 2 | 4)) else ch
            return ch, code, vk, text, mod_mask
        text = "" if (mod_mask & (1 | 2 | 4)) else ch
        return ch, "", ord(ch.upper()), text, mod_mask

    return primary, primary, 0, "", mod_mask


def _normalize_navigation_url(raw_url: str) -> str | None:
    candidate = raw_url.strip()
    if not candidate or any(ch.isspace() for ch in candidate):
        return None
    lower = candidate.lower()
    if lower.startswith(("javascript:", "data:", "vbscript:")):
        return None
    if lower.startswith(("http://", "https://", "about:", "file://", "chrome://")):
        return candidate
    if _BARE_DOMAIN_RE.match(candidate):
        return f"https://{candidate}"
    return None


def _matches_query(text: str, query: str | None) -> bool:
    if not query or not query.strip():
        return True
    hay = text.lower()
    clauses = [part.strip().lower() for part in query.split("|") if part.strip()]
    return not clauses or any(clause in hay for clause in clauses)


class BrowserCdpSurface:
    """Stateful JSON-RPC surface controller bridging HerLive orders to a CDP tab."""

    def __init__(self) -> None:
        self._cdp_host = "127.0.0.1"
        self._cdp_port = 9222
        self._target_url_filter = ""
        self._viewport_w = 1280
        self._viewport_h = 800
        self._image_quality = 80
        self._cursor_norm: list[int] = [500, 500]
        self._window_refs: dict[str, CdpTarget] = {}
        self._cdp: CdpClient | None = None

    def _get_client(self) -> CdpClient:
        if self._cdp is None:
            self._cdp = CdpClient(self._cdp_host, self._cdp_port, timeout_s=8.0)
        return self._cdp

    def _disconnect_hint(self) -> str:
        host_fmt = format_host_for_url(self._cdp_host)
        return (
            f"CDP disconnected ({host_fmt}:{self._cdp_port}) — launch Chrome/Chromium with "
            f"--remote-debugging-port={self._cdp_port} "
            f"(e.g. chrome --remote-debugging-port={self._cdp_port} "
            f"--user-data-dir=/tmp/chrome-cdp)"
        )

    def _norm_to_px(self, point: Any) -> tuple[int, int, int, int]:
        if not isinstance(point, list) or len(point) != 2:
            raise ValueError(f"Expected normalized [x, y] coordinate pair, got {point!r}")
        nx = _clamp_int(point[0], 0, 1000, 500)
        ny = _clamp_int(point[1], 0, 1000, 500)
        px = round((nx / 1000.0) * self._viewport_w)
        py = round((ny / 1000.0) * self._viewport_h)
        return nx, ny, px, py

    def _with_cdp_retry(self, fn: Callable[[CdpClient], _T]) -> _T:
        """Run a CDP operation with lazy connect and one clean reconnect on dropped socket."""
        cdp = self._get_client()
        was_connected = cdp.is_connected
        try:
            cdp.ensure_connected(url_filter=self._target_url_filter)
            return fn(cdp)
        except CdpConnectionError:
            cdp.disconnect()
            if not was_connected:
                raise
            cdp.ensure_connected(url_filter=self._target_url_filter)
            return fn(cdp)

    def handle_initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        settings = params.get("settings") if isinstance(params.get("settings"), dict) else {}
        if "cdp_host" in settings:
            try:
                self._cdp_host = validate_cdp_host(str(settings.get("cdp_host") or ""))
            except ValueError as exc:
                print(f"[browser-cdp-surface] ignoring invalid cdp_host: {exc}", file=sys.stderr)
                self._cdp_host = "127.0.0.1"
        if "cdp_port" in settings:
            try:
                self._cdp_port = validate_cdp_port(settings.get("cdp_port"), default=9222)
            except (TypeError, ValueError) as exc:
                print(f"[browser-cdp-surface] ignoring invalid cdp_port: {exc}", file=sys.stderr)
                self._cdp_port = 9222
        if isinstance(settings.get("target_url_filter"), str):
            self._target_url_filter = settings["target_url_filter"].strip()
        self._viewport_w = _clamp_int(settings.get("viewport_width"), 640, 2560, 1280)
        self._viewport_h = _clamp_int(settings.get("viewport_height"), 480, 1600, 800)
        self._image_quality = _clamp_int(settings.get("image_quality"), 40, 95, 80)
        if self._cdp is not None:
            self._cdp.disconnect()
            self._cdp = None

        return {
            "environment": {
                "platform": "browser",
                "os_label": "Chromium (CDP)",
                "modifier_key": "ctrl",
                "form_factor": "desktop",
                "supports_menu_bar": False,
                "copy_modifier": "ctrl",
                "app_examples": "'https://example.com', 'Chrome', 'Chromium'",
                "grounding_hint": (
                    "Background Chromium tab controlled directly over Chrome DevTools Protocol "
                    "(CDP) without taking host mouse or keyboard focus. Coordinates are 0..1000 "
                    "normalized to the CSS viewport; prefer visible links, buttons, and direct "
                    "open_app(url=...) navigation."
                ),
                "os_habits": (
                    "[Nav] Single browser viewport over CDP (no OS menu bar); use "
                    "open_app(url=...) to navigate directly and switch_window to switch open "
                    "tabs; [Items] Single click activates links/buttons, click(hover=true) "
                    "triggers CSS hover, right-click opens menus; [Input] Atomic type(at, text) "
                    "inserts text directly into DOM inputs without host cursor interference."
                ),
            },
            "capabilities": {
                "surface": "browser",
                "supports_ax": False,
                "supports_windows": True,
                "supports_menu_bar": False,
                "supports_zoom": False,
            },
        }

    def handle_observe(self, params: dict[str, Any]) -> dict[str, Any]:
        include_frame = bool(params.get("include_frame", True))
        query = str(params["query"]).strip() if isinstance(params.get("query"), str) else None

        try:
            return self._with_cdp_retry(
                lambda cdp: self._observe_connected(
                    cdp, include_frame=include_frame, query=query
                )
            )
        except CdpConnectionError as exc:
            hint = self._disconnect_hint()
            host_label = format_host_for_url(self._cdp_host)
            return {
                "fg_label": f"CDP disconnected ({host_label}:{self._cdp_port})",
                "cursor_norm": None,
                "view": {
                    "window": "CDP Disconnected",
                    "targets": [hint, f"Detail: {exc}"],
                },
            }

    def _observe_connected(
        self, cdp: CdpClient, *, include_frame: bool, query: str | None
    ) -> dict[str, Any]:
        eval_res = cdp.call(
            "Runtime.evaluate",
            {
                "expression": _OBSERVE_JS,
                "returnByValue": True,
                "awaitPromise": False,
            },
        )
        remote_obj = eval_res.get("result")
        page_info = (
            remote_obj.get("value")
            if isinstance(remote_obj, dict) and isinstance(remote_obj.get("value"), dict)
            else {}
        )

        dom_w = _clamp_int(page_info.get("width"), 0, 8192, 0)
        dom_h = _clamp_int(page_info.get("height"), 0, 8192, 0)
        if dom_w > 0 and dom_h > 0:
            self._viewport_w = dom_w
            self._viewport_h = dom_h

        active_target = cdp.target
        fallback_title = active_target.title if active_target else ""
        title = str(page_info.get("title") or fallback_title).strip()
        url = str(page_info.get("url") or (active_target.url if active_target else "")).strip()

        target_lines: list[str] = []
        raw_targets = page_info.get("targets")
        if isinstance(raw_targets, list):
            for entry in raw_targets:
                if not isinstance(entry, dict):
                    continue
                role = str(entry.get("role") or "item").strip()[:20]
                label = str(entry.get("label") or "").strip()[:48]
                nx = _clamp_int(entry.get("nx"), 0, 1000, 500)
                ny = _clamp_int(entry.get("ny"), 0, 1000, 500)
                line = f"[{role}] {label} @({nx}, {ny})" if label else f"[{role}] @({nx}, {ny})"
                if _matches_query(line, query):
                    target_lines.append(line)

        self._refresh_window_refs(cdp, target_lines)

        if title and url:
            fg_label = f"{title} — {url}"
        else:
            fg_label = title or url or "Browser Tab (CDP)"

        out: dict[str, Any] = {
            "fg_label": fg_label,
            "cursor_norm": list(self._cursor_norm),
            "view": {
                "window": title or url or "Browser Tab",
                "targets": target_lines,
            },
        }

        if include_frame:
            shot = cdp.call(
                "Page.captureScreenshot",
                {
                    "format": "jpeg",
                    "quality": self._image_quality,
                },
            )
            frame_b64 = str(shot.get("data") or "").strip()
            if frame_b64:
                raw_bytes = base64.b64decode(frame_b64, validate=True)
                dims = detect_image_dimensions(raw_bytes)
                if dims is not None:
                    frame_w, frame_h, frame_mime = dims
                else:
                    frame_w, frame_h, frame_mime = self._viewport_w, self._viewport_h, "image/jpeg"
                out.update(
                    {
                        "frame_b64": frame_b64,
                        "frame_mime": frame_mime,
                        "frame_width": frame_w,
                        "frame_height": frame_h,
                    }
                )
        return out

    def _refresh_window_refs(self, cdp: CdpClient, target_lines: list[str]) -> None:
        self._window_refs.clear()
        try:
            all_pages = cdp.list_targets()
        except CdpConnectionError:
            return
        active_id = cdp.target.target_id if cdp.target is not None else ""
        ref_idx = 0
        for tab in all_pages:
            if tab.target_id == active_id:
                continue
            ref = f"w{ref_idx}"
            ref_idx += 1
            self._window_refs[ref] = tab
            desc = f"{tab.title} — {tab.url}" if (tab.title and tab.url) else (tab.title or tab.url)
            target_lines.append(f"[{ref}] {desc}")

    def handle_execute(self, params: dict[str, Any]) -> dict[str, Any]:
        order = params.get("order") if isinstance(params.get("order"), dict) else {}
        op = str(order.get("op") or "").strip().lower()
        args = order.get("args") if isinstance(order.get("args"), dict) else {}

        try:
            return self._with_cdp_retry(lambda cdp: self._execute_connected(cdp, op, args))
        except CdpConnectionError as exc:
            return {
                "status": "error",
                "delivery": "not_sent",
                "error_code": "transport_lost",
                "evidence": f"{self._disconnect_hint()}. ({exc})",
                "await_vision": False,
                "executed_at_ms": _now_ms(),
            }
        except (TypeError, ValueError) as exc:
            return {
                "status": "error",
                "delivery": "not_sent",
                "error_code": "invalid_argument",
                "evidence": str(exc),
                "await_vision": False,
                "executed_at_ms": _now_ms(),
            }
        except CdpError as exc:
            return {
                "status": "error",
                "delivery": "not_sent",
                "error_code": "action_failed",
                "evidence": str(exc),
                "await_vision": False,
                "executed_at_ms": _now_ms(),
            }

    def _execute_connected(self, cdp: CdpClient, op: str, args: dict[str, Any]) -> dict[str, Any]:
        if op == "click":
            return self._op_click(cdp, args)
        if op == "type":
            return self._op_type(cdp, args)
        if op == "press":
            return self._op_press(cdp, args)
        if op == "scroll":
            return self._op_scroll(cdp, args)
        if op == "drag":
            return self._op_drag(cdp, args)
        if op in ("open_app", "navigate"):
            return self._op_navigate(cdp, args)
        if op == "switch_window":
            return self._op_switch_window(cdp, args)
        if op == "inspect":
            return self._op_inspect(cdp, args)
        return {
            "status": "error",
            "delivery": "not_sent",
            "error_code": "unsupported",
            "evidence": f"Unsupported Browser CDP operation: {op!r}",
            "await_vision": False,
            "executed_at_ms": _now_ms(),
        }

    def _dispatch_mouse_click(
        self,
        cdp: CdpClient,
        *,
        x: int,
        y: int,
        button: str = "left",
        clicks: int = 1,
        modifiers: int = 0,
        hold_ms: int = 0,
    ) -> None:
        buttons_mask = 2 if button == "right" else (4 if button == "middle" else 1)
        cdp.call(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": x, "y": y, "modifiers": modifiers},
        )
        for click_idx in range(1, clicks + 1):
            cdp.call(
                "Input.dispatchMouseEvent",
                {
                    "type": "mousePressed",
                    "x": x,
                    "y": y,
                    "button": button,
                    "buttons": buttons_mask,
                    "clickCount": click_idx,
                    "modifiers": modifiers,
                },
            )
            if hold_ms > 0 and clicks == 1:
                time.sleep(min(hold_ms, 2000) / 1000.0)
            cdp.call(
                "Input.dispatchMouseEvent",
                {
                    "type": "mouseReleased",
                    "x": x,
                    "y": y,
                    "button": button,
                    "buttons": 0,
                    "clickCount": click_idx,
                    "modifiers": modifiers,
                },
            )

    def _dispatch_key_event(
        self,
        cdp: CdpClient,
        *,
        key: str,
        code: str,
        vk: int,
        text: str = "",
        modifiers: int = 0,
        commands: list[str] | None = None,
    ) -> None:
        down_params: dict[str, Any] = {
            "type": "keyDown",
            "key": key,
            "code": code,
            "windowsVirtualKeyCode": vk,
            "nativeVirtualKeyCode": vk,
            "modifiers": modifiers,
        }
        if text:
            down_params["text"] = text
            down_params["unmodifiedText"] = text
        if commands:
            down_params["commands"] = commands
        cdp.call("Input.dispatchKeyEvent", down_params)

        up_params: dict[str, Any] = {
            "type": "keyUp",
            "key": key,
            "code": code,
            "windowsVirtualKeyCode": vk,
            "nativeVirtualKeyCode": vk,
            "modifiers": modifiers,
        }
        cdp.call("Input.dispatchKeyEvent", up_params)

    def _op_click(self, cdp: CdpClient, args: dict[str, Any]) -> dict[str, Any]:
        nx, ny, x, y = self._norm_to_px(args.get("at"))
        self._cursor_norm = [nx, ny]
        modifiers = _resolve_modifiers(args.get("modifiers"))
        hold_ms = _clamp_int(args.get("hold_ms"), 0, 2000, 0)

        if bool(args.get("hover", False)):
            cdp.call(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "x": x, "y": y, "modifiers": modifiers},
            )
            if hold_ms > 0:
                time.sleep(hold_ms / 1000.0)
            return {
                "status": "verified",
                "delivery": "delivered",
                "evidence": f"Hovered at viewport ({x}, {y}) [norm {nx}, {ny}].",
                "await_vision": True,
                "executed_at_ms": _now_ms(),
            }

        raw_button = str(args.get("button") or "left").strip().lower()
        button = raw_button if raw_button in ("left", "right", "middle") else "left"
        raw_clicks = args.get("clicks") if "clicks" in args else args.get("count", 1)
        clicks = _clamp_int(raw_clicks, 1, 3, 1)

        self._dispatch_mouse_click(
            cdp,
            x=x,
            y=y,
            button=button,
            clicks=clicks,
            modifiers=modifiers,
            hold_ms=hold_ms,
        )
        return {
            "status": "verified",
            "delivery": "delivered",
            "evidence": (
                f"Dispatched {button} click (x{clicks}) at viewport ({x}, {y}) "
                f"[norm {nx}, {ny}]."
            ),
            "await_vision": True,
            "executed_at_ms": _now_ms(),
        }

    def _op_type(self, cdp: CdpClient, args: dict[str, Any]) -> dict[str, Any]:
        text = args.get("text")
        if not isinstance(text, str):
            raise TypeError("type requires a string 'text' argument")

        clicked_note = ""
        if args.get("at") is not None:
            nx, ny, x, y = self._norm_to_px(args["at"])
            self._cursor_norm = [nx, ny]
            self._dispatch_mouse_click(cdp, x=x, y=y, button="left", clicks=1)
            clicked_note = f" after focusing ({x}, {y})"

        if bool(args.get("replace", False)):
            self._dispatch_key_event(
                cdp,
                key="a",
                code="KeyA",
                vk=65,
                modifiers=2,
                commands=["selectAll"],
            )
            self._dispatch_key_event(cdp, key="Backspace", code="Backspace", vk=8)

        cdp.call("Input.insertText", {"text": text})

        submitted = bool(args.get("submit", False) or args.get("enter", False))
        if submitted:
            self._dispatch_key_event(cdp, key="Enter", code="Enter", vk=13, text="\r")

        return {
            "status": "verified",
            "delivery": "delivered",
            "evidence": (
                f"Inserted {len(text)} chars via CDP{clicked_note}"
                + (" and pressed Enter." if submitted else ".")
            ),
            "await_vision": True,
            "executed_at_ms": _now_ms(),
        }

    def _op_press(self, cdp: CdpClient, args: dict[str, Any]) -> dict[str, Any]:
        raw_keys = args.get("keys") if args.get("keys") is not None else args.get("key")
        if not isinstance(raw_keys, str) or not raw_keys.strip():
            raise ValueError("press requires a non-empty 'keys' string")
        key, code, vk, text, modifiers = _parse_key_chord(raw_keys)
        self._dispatch_key_event(
            cdp,
            key=key,
            code=code,
            vk=vk,
            text=text,
            modifiers=modifiers,
        )
        return {
            "status": "verified",
            "delivery": "delivered",
            "evidence": f"Dispatched key chord '{raw_keys.strip()}' (key={key}, mod={modifiers}).",
            "await_vision": True,
            "executed_at_ms": _now_ms(),
        }

    def _op_scroll(self, cdp: CdpClient, args: dict[str, Any]) -> dict[str, Any]:
        point = args.get("at") if args.get("at") is not None else [500, 500]
        nx, ny, x, y = self._norm_to_px(point)
        self._cursor_norm = [nx, ny]
        modifiers = _resolve_modifiers(args.get("modifiers"))

        if "delta_x" in args or "delta_y" in args:
            delta_x = _clamp_int(args.get("delta_x"), -5000, 5000, 0)
            delta_y = _clamp_int(args.get("delta_y"), -5000, 5000, 0)
            direction = "custom"
        else:
            direction = str(args.get("direction") or "down").strip().lower()
            amount = _clamp_int(args.get("amount"), 1, 30, 5)
            step_y = max(60, round(self._viewport_h * 0.10)) * amount
            step_x = max(60, round(self._viewport_w * 0.10)) * amount
            if direction == "down":
                delta_x, delta_y = 0, step_y
            elif direction == "up":
                delta_x, delta_y = 0, -step_y
            elif direction == "right":
                delta_x, delta_y = step_x, 0
            elif direction == "left":
                delta_x, delta_y = -step_x, 0
            else:
                raise ValueError(f"Unsupported scroll direction: {direction!r}")

        cdp.call(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel",
                "x": x,
                "y": y,
                "deltaX": delta_x,
                "deltaY": delta_y,
                "modifiers": modifiers,
            },
        )
        return {
            "status": "verified",
            "delivery": "delivered",
            "evidence": (
                f"Scrolled {direction} (deltaX={delta_x}, deltaY={delta_y}) at viewport ({x}, {y})."
            ),
            "await_vision": True,
            "executed_at_ms": _now_ms(),
        }

    def _op_drag(self, cdp: CdpClient, args: dict[str, Any]) -> dict[str, Any]:
        raw_points = args.get("points")
        if raw_points is None and args.get("from") is not None and args.get("to") is not None:
            raw_points = [args["from"], args["to"]]
        if not isinstance(raw_points, list) or len(raw_points) < 2:
            raise ValueError("drag requires 'points' with at least 2 [x, y] waypoints")

        px_points = [self._norm_to_px(pt) for pt in raw_points]
        modifiers = _resolve_modifiers(args.get("modifiers"))
        steps_per_seg = _clamp_int(args.get("steps"), 2, 24, 6)
        hold_ms = _clamp_int(args.get("hold_ms"), 0, 1500, 0)

        _, _, start_x, start_y = px_points[0]
        cdp.call(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": start_x, "y": start_y, "modifiers": modifiers},
        )
        cdp.call(
            "Input.dispatchMouseEvent",
            {
                "type": "mousePressed",
                "x": start_x,
                "y": start_y,
                "button": "left",
                "buttons": 1,
                "clickCount": 1,
                "modifiers": modifiers,
            },
        )
        if hold_ms > 0:
            time.sleep(hold_ms / 1000.0)

        for idx in range(len(px_points) - 1):
            _, _, x0, y0 = px_points[idx]
            _, _, x1, y1 = px_points[idx + 1]
            for step in range(1, steps_per_seg + 1):
                t = step / steps_per_seg
                ix = round(x0 + (x1 - x0) * t)
                iy = round(y0 + (y1 - y0) * t)
                cdp.call(
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseMoved",
                        "x": ix,
                        "y": iy,
                        "button": "left",
                        "buttons": 1,
                        "modifiers": modifiers,
                    },
                )

        end_nx, end_ny, end_x, end_y = px_points[-1]
        cdp.call(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseReleased",
                "x": end_x,
                "y": end_y,
                "button": "left",
                "buttons": 0,
                "clickCount": 1,
                "modifiers": modifiers,
            },
        )
        self._cursor_norm = [end_nx, end_ny]
        return {
            "status": "verified",
            "delivery": "delivered",
            "evidence": (
                f"Dragged from ({start_x}, {start_y}) to ({end_x}, {end_y}) "
                f"across {len(px_points)} waypoints."
            ),
            "await_vision": True,
            "executed_at_ms": _now_ms(),
        }

    def _op_navigate(self, cdp: CdpClient, args: dict[str, Any]) -> dict[str, Any]:
        raw_url = str(args.get("url") or "").strip()
        raw_name = str(args.get("name") or "").strip()
        target_url = _normalize_navigation_url(raw_url) or _normalize_navigation_url(raw_name)
        if not target_url:
            return {
                "status": "error",
                "delivery": "not_sent",
                "error_code": "unsupported",
                "evidence": (
                    "Browser CDP Surface controls browser tabs only; pass a valid http(s) URL "
                    "in open_app(url='https://...') or navigate(url=...)."
                ),
                "await_vision": False,
                "executed_at_ms": _now_ms(),
            }

        res = cdp.call("Page.navigate", {"url": target_url})
        err_text = res.get("errorText")
        if isinstance(err_text, str) and err_text.strip():
            return {
                "status": "error",
                "delivery": "delivered",
                "error_code": "action_failed",
                "evidence": f"Navigation to {target_url} failed: {err_text.strip()}",
                "await_vision": True,
                "executed_at_ms": _now_ms(),
            }
        return {
            "status": "verified",
            "delivery": "delivered",
            "evidence": f"Navigated browser tab to {target_url}.",
            "await_vision": True,
            "executed_at_ms": _now_ms(),
        }

    def _op_switch_window(self, cdp: CdpClient, args: dict[str, Any]) -> dict[str, Any]:
        raw_target = str(
            args.get("target")
            or args.get("query")
            or args.get("title")
            or args.get("url")
            or args.get("name")
            or ""
        ).strip()
        if not raw_target:
            raise ValueError("switch_window requires 'target' (e.g. 'w0' or a title/URL substring)")

        pages = cdp.list_targets()
        matched: CdpTarget | None = None

        if _WINDOW_REF_RE.match(raw_target):
            cached = self._window_refs.get(raw_target)
            if cached is not None:
                matched = next((p for p in pages if p.target_id == cached.target_id), cached)
            else:
                idx = int(raw_target[1:])
                active_id = cdp.target.target_id if cdp.target is not None else ""
                others = [p for p in pages if p.target_id != active_id]
                if 0 <= idx < len(others):
                    matched = others[idx]

        if matched is None:
            needle = raw_target.lower()
            for page in pages:
                if (
                    page.target_id == raw_target
                    or needle in page.title.lower()
                    or needle in page.url.lower()
                ):
                    matched = page
                    break

        if matched is None:
            avail = ", ".join(
                f"{p.title or 'Untitled'} ({p.url})" for p in pages[:6]
            ) or "none"
            return {
                "status": "error",
                "delivery": "not_sent",
                "error_code": "not_found",
                "evidence": f"No browser tab matched {raw_target!r}. Open tabs: {avail}.",
                "await_vision": False,
                "executed_at_ms": _now_ms(),
            }

        cdp.switch_target(matched)
        label = (
            f"{matched.title} — {matched.url}"
            if (matched.title and matched.url)
            else (matched.title or matched.url or matched.target_id)
        )
        return {
            "status": "verified",
            "delivery": "delivered",
            "evidence": f"Switched CDP session to tab: {label}.",
            "await_vision": True,
            "executed_at_ms": _now_ms(),
        }

    def _op_inspect(self, cdp: CdpClient, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        eval_res = cdp.call(
            "Runtime.evaluate",
            {
                "expression": (
                    "String((document.body && document.body.innerText) || '').slice(0, 4000)"
                ),
                "returnByValue": True,
            },
        )
        remote_obj = eval_res.get("result")
        text = str(remote_obj.get("value") or "") if isinstance(remote_obj, dict) else ""
        if query:
            lines = [ln for ln in text.splitlines() if _matches_query(ln, query)]
            text = "\n".join(lines[:40])
        return {
            "status": "verified",
            "delivery": "delivered",
            "evidence": text[:3000] or "(empty page text)",
            "await_vision": False,
            "executed_at_ms": _now_ms(),
        }

    def handle_shutdown(self) -> dict[str, Any]:
        if self._cdp is not None:
            self._cdp.disconnect()
            self._cdp = None
        return {"ok": True}


def _send(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> int:
    surface = BrowserCdpSurface()
    try:
        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except ValueError as exc:
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": f"Invalid JSON: {exc}"},
                    }
                )
                continue
            if not isinstance(req, dict):
                continue

            req_id = req.get("id")
            method = str(req.get("method") or "")
            params = req.get("params") if isinstance(req.get("params"), dict) else {}

            if method == "initialize":
                _send({"jsonrpc": "2.0", "id": req_id, "result": surface.handle_initialize(params)})
            elif method == "observe":
                _send({"jsonrpc": "2.0", "id": req_id, "result": surface.handle_observe(params)})
            elif method == "execute":
                _send({"jsonrpc": "2.0", "id": req_id, "result": surface.handle_execute(params)})
            elif method == "shutdown":
                _send({"jsonrpc": "2.0", "id": req_id, "result": surface.handle_shutdown()})
                break
            else:
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Unknown method: {method}"},
                    }
                )
    finally:
        surface.handle_shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
