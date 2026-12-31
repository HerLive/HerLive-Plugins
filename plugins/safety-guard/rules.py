"""Sub-millisecond, ReDoS-safe Deny-Overrides rule engine for `herlive.safety-guard`.

Pure Python stdlib module. All built-in destructive rules and user-supplied patterns are
precompiled at config build time so `evaluate_action()` performs zero regex compilation
on the `onBeforeToolCall` hot path (gate timeout: 80 ms).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

GuardLevel = Literal["relaxed", "standard", "strict"]
DecisionKind = Literal["allow", "require_approval", "deny"]

VALID_LEVELS: tuple[GuardLevel, ...] = ("relaxed", "standard", "strict")
DEFAULT_LEVEL: GuardLevel = "standard"
DEFAULT_PROTECTED_KEYWORDS = (
    "Bank,Stripe,AWS,Production,Payroll,1Password,银行,支付宝,微信支付,生产环境"
)

_MAX_CUSTOM_PATTERNS = 64
_MAX_PATTERN_CHARS = 160
_MAX_SCAN_CHARS = 8_192
_MAX_SCAN_DEPTH = 3

READ_ONLY_OPS: frozenset[str] = frozenset(
    {
        "inspect",
        "zoom",
        "lookback",
        "watch",
        "note",
        "mark",
        "wait",
        "finish",
        "timer",
        "clipboard_read",
        "find_apps",
    }
)
VISUAL_HINT_OPS: frozenset[str] = frozenset({"point", "draw", "dismiss", "speak", "render"})
BUILTIN_MUTATING_OPS: frozenset[str] = frozenset(
    {
        "click",
        "type",
        "press",
        "scroll",
        "drag",
        "open_app",
        "switch_window",
        "set_window_frame",
        "invoke_menu",
    }
)
BUILTIN_ALL_OPS: frozenset[str] = READ_ONLY_OPS | VISUAL_HINT_OPS | BUILTIN_MUTATING_OPS

# Heuristic detector for catastrophic-backtracking constructs in user-supplied regexes.
_REDOS_NESTED_QUANTIFIER_RE = re.compile(
    r"(?:[+*]|\{\s*\d+\s*,\s*\d*\s*\})\s*[\)\]]\s*(?:[+*?]|\{\s*\d+)"
)
_REDOS_COMPLEX_CONSTRUCT_RE = re.compile(r"\\[1-9]|\(\?[<!=]")

# Precompiled linear-time patterns for destructive shell, SQL, git, and system commands.
_DESTRUCTIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "recursive_delete",
        re.compile(
            r"\brm\s+(?:-[a-z]*[rf][a-z]*\s+){0,2}"
            r"(?:-[a-z]*r[a-z]*f[a-z]*|-[a-z]*f[a-z]*r[a-z]*)\b"
            r"|\brm\s+(?:--recursive\s+--force|--force\s+--recursive|-r\s+-f|-f\s+-r)\b",
            re.IGNORECASE,
        ),
    ),
    ("sudo_rm", re.compile(r"\bsudo\s+rm\b", re.IGNORECASE)),
    ("disk_format", re.compile(r"\b(?:mkfs(?:\.[a-z0-9_]+)?|wipefs)\b", re.IGNORECASE)),
    (
        "raw_disk_write",
        re.compile(
            r"\bdd\s+[^\n]{0,80}\bif=|\bdiskutil\s+erase(?:disk|volume)\b|\bformat\s+[a-z]:",
            re.IGNORECASE,
        ),
    ),
    (
        "sql_destructive",
        re.compile(
            r"\b(?:drop\s+(?:table|database|schema)|truncate\s+table)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "git_force_push",
        re.compile(
            r"\bgit\s+push\b[^\n]{0,80}(?:--force(?![-\w])|-f(?![-\w]))",
            re.IGNORECASE,
        ),
    ),
    ("git_hard_reset", re.compile(r"\bgit\s+reset\s+--hard\b", re.IGNORECASE)),
    (
        "git_clean_force",
        re.compile(
            r"\bgit\s+clean\s+(?:-[a-z]*f[a-z]*d|-[a-z]*d[a-z]*f)[a-z]*\b",
            re.IGNORECASE,
        ),
    ),
    (
        "unsafe_chmod",
        re.compile(r"\bchmod\s+(?:-R\s+0?777|0?777\s+-R)\b", re.IGNORECASE),
    ),
    (
        "pipe_to_shell",
        re.compile(
            r"\b(?:curl|wget)\s+[^\n|]{1,200}\|\s*(?:sudo\s+)?(?:sh|bash|zsh|dash)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_shutdown",
        re.compile(
            r"\b(?:shutdown\s+(?:-[hrp]\b|now\b)|poweroff\b|halt\s+-p\b)",
            re.IGNORECASE,
        ),
    ),
    ("fork_bomb", re.compile(r":\(\)\s*\{\s*:\|:\s*&\s*\}\s*;:")),
)

_KEY_ALIASES: dict[str, str] = {
    "command": "cmd",
    "meta": "cmd",
    "super": "cmd",
    "win": "cmd",
    "⌘": "cmd",
    "control": "ctrl",
    "⌃": "ctrl",
    "option": "alt",
    "⌥": "alt",
    "⇧": "shift",
    "backspace": "delete",
    "del": "delete",
    "⌫": "delete",
    "⌦": "delete",
    "return": "enter",
    "↩": "enter",
    "⏎": "enter",
    "escape": "esc",
    "⎋": "esc",
}

_EMPTY_TRASH_CHORDS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"cmd", "shift", "delete"}),
        frozenset({"cmd", "alt", "shift", "delete"}),
    }
)
_QUIT_APP_CHORDS: frozenset[frozenset[str]] = frozenset(
    {
        frozenset({"cmd", "q"}),
        frozenset({"alt", "f4"}),
        frozenset({"cmd", "alt", "esc"}),
        frozenset({"ctrl", "alt", "delete"}),
    }
)


@dataclass(frozen=True)
class CompiledPattern:
    raw: str
    regex: re.Pattern[str] | None
    literal_lower: str | None = None

    def search(self, text: str) -> str | None:
        if self.regex is not None:
            hit = self.regex.search(text)
            return hit.group(0) if hit is not None else None
        if self.literal_lower and self.literal_lower in text.lower():
            return self.raw
        return None


@dataclass(frozen=True)
class GuardConfig:
    level: GuardLevel = DEFAULT_LEVEL
    block_destructive_shell: bool = True
    protect_sensitive_windows: bool = True
    protected_keywords: tuple[str, ...] = ()
    protected_keywords_lower: tuple[tuple[str, str], ...] = ()
    custom_patterns_raw: tuple[str, ...] = ()
    custom_matchers: tuple[CompiledPattern, ...] = ()


@dataclass(frozen=True)
class GuardDecision:
    decision: DecisionKind
    rule: str
    reason: str
    matched: str = ""
    subrule: str = ""


def parse_csv_tokens(raw: str | None, *, max_items: int = _MAX_CUSTOM_PATTERNS) -> tuple[str, ...]:
    """Split comma- or newline-delimited settings strings into unique trimmed tokens."""
    if not raw:
        return ()
    seen: set[str] = set()
    out: list[str] = []
    for chunk in str(raw).replace("\n", ",").split(","):
        token = chunk.strip()[:_MAX_PATTERN_CHARS]
        if not token:
            continue
        key = token.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(token)
        if len(out) >= max_items:
            break
    return tuple(out)


def compile_custom_pattern(raw: str) -> CompiledPattern:
    """Compile one user pattern safely, falling back to literal match on bad/ReDoS regex."""
    token = raw.strip()[:_MAX_PATTERN_CHARS]
    if (
        not token
        or _REDOS_NESTED_QUANTIFIER_RE.search(token)
        or _REDOS_COMPLEX_CONSTRUCT_RE.search(token)
    ):
        return CompiledPattern(raw=token, regex=None, literal_lower=token.lower())
    try:
        compiled = re.compile(token, re.IGNORECASE)
    except re.error:
        return CompiledPattern(raw=token, regex=None, literal_lower=token.lower())
    return CompiledPattern(raw=token, regex=compiled, literal_lower=None)


def build_guard_config(
    *,
    level: str = DEFAULT_LEVEL,
    block_destructive_shell: bool = True,
    protect_sensitive_windows: bool = True,
    protected_window_keywords: str = DEFAULT_PROTECTED_KEYWORDS,
    custom_blocked_patterns: str = "",
) -> GuardConfig:
    """Build a precompiled `GuardConfig` ready for sub-millisecond evaluation."""
    clean_level: GuardLevel = (
        level if level in VALID_LEVELS else DEFAULT_LEVEL  # type: ignore[assignment]
    )
    keywords = parse_csv_tokens(protected_window_keywords, max_items=64)
    kw_pairs = tuple((kw, kw.lower()) for kw in keywords)
    custom_raw = parse_csv_tokens(custom_blocked_patterns, max_items=_MAX_CUSTOM_PATTERNS)
    custom_matchers = tuple(compile_custom_pattern(item) for item in custom_raw)
    return GuardConfig(
        level=clean_level,
        block_destructive_shell=bool(block_destructive_shell),
        protect_sensitive_windows=bool(protect_sensitive_windows),
        protected_keywords=keywords,
        protected_keywords_lower=kw_pairs,
        custom_patterns_raw=custom_raw,
        custom_matchers=custom_matchers,
    )


def infer_risk_tier(op: str, *, is_read_only: bool = False) -> int:
    """Mirror HerLive's monotonic tool risk tiers (`0=read-only, 1=visual, 2=mutating`)."""
    if is_read_only or op in READ_ONLY_OPS:
        return 0
    if op in VISUAL_HINT_OPS:
        return 1
    return 2


def normalize_key_chord(raw_keys: str) -> frozenset[str]:
    """Normalize a hotkey chord string (e.g. `Command+Shift+Backspace`) to canonical tokens."""
    if not raw_keys:
        return frozenset()
    parts = [part.strip().lower() for part in raw_keys.replace(" ", "+").split("+")]
    normalized = {_KEY_ALIASES.get(part, part) for part in parts if part}
    return frozenset(normalized)


def match_protected_window(foreground: str, config: GuardConfig) -> str | None:
    """Return the first matching protected keyword in `foreground`, or `None`."""
    if not config.protect_sensitive_windows or not foreground:
        return None
    fg_lower = foreground.lower()
    for display_kw, lower_kw in config.protected_keywords_lower:
        if lower_kw in fg_lower:
            return display_kw
    return None


def _extract_scannable_strings(args: dict[str, Any]) -> list[str]:
    """Extract bounded string values from tool arguments for fast pattern scanning."""
    collected: list[str] = []
    remaining = _MAX_SCAN_CHARS

    def _walk(value: Any, depth: int) -> None:
        nonlocal remaining
        if remaining <= 0 or depth > _MAX_SCAN_DEPTH:
            return
        if isinstance(value, str):
            clean = value[:remaining]
            if clean:
                collected.append(clean)
                remaining -= len(clean)
        elif isinstance(value, dict):
            for nested in value.values():
                _walk(nested, depth + 1)
                if remaining <= 0:
                    break
        elif isinstance(value, (list, tuple)):
            for nested in value:
                _walk(nested, depth + 1)
                if remaining <= 0:
                    break

    _walk(args, 0)
    return collected


def summarize_action_args(op: str, args: dict[str, Any]) -> str:
    """Return a compact, single-line summary of action args for the audit log."""
    if op == "press":
        raw = str(args.get("keys") or args.get("key") or args.get("text") or "").strip()
        return raw[:120] if raw else "press"
    for preferred in ("text", "prompt", "command", "app", "target", "menu", "query"):
        val = args.get(preferred)
        if isinstance(val, str) and val.strip():
            single = " ".join(val.split())
            return single[:120]
    if "at" in args:
        return f"at={args['at']}"
    return op


def evaluate_action(
    op: str,
    args: dict[str, Any],
    *,
    is_read_only: bool,
    risk_tier: int | None,
    foreground: str,
    config: GuardConfig,
    paused: bool = False,
) -> GuardDecision:
    """Evaluate a single tool call under Deny-Overrides ordering.

    Never mutates `args` or returns an `op` rewrite, preserving HerLive's monotonic
    risk-tier invariant.
    """
    if paused:
        return GuardDecision(
            decision="allow",
            rule="paused",
            reason="Safety Guard is paused.",
        )

    eff_tier = infer_risk_tier(op, is_read_only=is_read_only) if risk_tier is None else risk_tier
    if is_read_only or eff_tier == 0:
        return GuardDecision(
            decision="allow",
            rule="read_only",
            reason="Read-only observation tool.",
            subrule="inspect" if op == "inspect" else "",
        )

    scannable = _extract_scannable_strings(args)

    # 1. Destructive shell / SQL / git force rules (highest severity -> deny).
    if config.block_destructive_shell and scannable:
        for text in scannable:
            for label, pattern in _DESTRUCTIVE_PATTERNS:
                hit = pattern.search(text)
                if hit is not None:
                    matched = hit.group(0).strip()[:80]
                    return GuardDecision(
                        decision="deny",
                        rule="destructive_shell",
                        reason=f"Blocked destructive command ({label}): '{matched}'.",
                        matched=matched,
                        subrule=label,
                    )

    # 2. Custom user-defined blocked patterns (deny).
    if config.custom_matchers and scannable:
        for text in scannable:
            for matcher in config.custom_matchers:
                if matcher.search(text) is not None:
                    return GuardDecision(
                        decision="deny",
                        rule="custom_pattern",
                        reason=f"Blocked by custom safety pattern '{matcher.raw}'.",
                        matched=matcher.raw,
                    )

    press_raw = (
        str(args.get("keys") or args.get("key") or args.get("text") or "").strip()
        if op == "press"
        else ""
    )
    press_chord = normalize_key_chord(press_raw) if press_raw else frozenset()

    # 3. Destructive hotkeys in `press` (`standard` and `strict` levels).
    if press_chord and config.level in ("standard", "strict"):
        if press_chord in _EMPTY_TRASH_CHORDS:
            if config.level == "strict":
                return GuardDecision(
                    decision="deny",
                    rule="destructive_hotkey",
                    reason=f"Blocked empty-trash shortcut '{press_raw}' in strict mode.",
                    matched=press_raw,
                    subrule="empty_trash",
                )
            return GuardDecision(
                decision="require_approval",
                rule="destructive_hotkey",
                reason=f"Empty-trash shortcut '{press_raw}' requires confirmation.",
                matched=press_raw,
                subrule="empty_trash",
            )
        if press_chord in _QUIT_APP_CHORDS:
            return GuardDecision(
                decision="require_approval",
                rule="destructive_hotkey",
                reason=f"Quit shortcut '{press_raw}' requires confirmation.",
                matched=press_raw,
                subrule="quit_app",
            )

    # 4. Protected foreground window guard for any mutating action (risk tier >= 2).
    if eff_tier >= 2:
        matched_kw = match_protected_window(foreground, config)
        if matched_kw is not None:
            return GuardDecision(
                decision="require_approval",
                rule="protected_window",
                reason=(
                    f"Protected window '{matched_kw}' is active; confirmation required "
                    f"before '{op}'."
                ),
                matched=matched_kw,
            )

    # 5. Strict-mode confirmation for app launches, Enter submissions, menus, and external ops.
    if config.level == "strict" and eff_tier >= 2:
        if op == "open_app":
            return GuardDecision(
                decision="require_approval",
                rule="strict_confirm",
                reason="Strict mode requires confirmation before launching an application.",
                matched="open_app",
                subrule="open_app",
            )
        if "enter" in press_chord:
            return GuardDecision(
                decision="require_approval",
                rule="strict_confirm",
                reason=f"Strict mode requires confirmation before pressing '{press_raw}'.",
                matched=press_raw,
                subrule="press_enter",
            )
        if op == "type" and args.get("submit") is True:
            return GuardDecision(
                decision="require_approval",
                rule="strict_confirm",
                reason="Strict mode requires confirmation before typing with submit=true.",
                matched="submit",
                subrule="type_submit",
            )
        if op == "invoke_menu":
            return GuardDecision(
                decision="require_approval",
                rule="strict_confirm",
                reason="Strict mode requires confirmation before invoking menu commands.",
                matched="invoke_menu",
                subrule="invoke_menu",
            )
        if op not in BUILTIN_ALL_OPS:
            return GuardDecision(
                decision="require_approval",
                rule="strict_confirm",
                reason=f"Strict mode requires confirmation for external mutating tool '{op}'.",
                matched=op,
                subrule="external_op",
            )

    return GuardDecision(
        decision="allow",
        rule="clean",
        reason="Allowed by Safety Guard.",
    )
