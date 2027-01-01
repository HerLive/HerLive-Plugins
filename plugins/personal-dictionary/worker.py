#!/usr/bin/env python3
"""Personal Dictionary runtime worker (JSON-RPC 2.0 over stdio).

Maintains `<data_dir>/dictionary.json`, pushes compiled `AsrLexiconEntry` rules via
`asr.update_lexicon`, serves `dictionary` (stage) and `quick-dict` (sidebar) UI panels,
and mines privacy-safe auto-learn candidates from self-corrections and screen entities.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from typing import Any

try:
    from pypinyin import Style as _PypinyinStyle  # optional extra
    from pypinyin import lazy_pinyin as _lazy_pinyin  # optional extra
except ImportError:
    _PypinyinStyle = None
    _lazy_pinyin = None

MAX_ENTRIES = 2_000
MAX_CANDIDATES = 60
_SELF_CORRECTION_WINDOW_MS = 45_000
_TOKEN_SCAN_RE = re.compile(r"[\u4e00-\u9fff]|[A-Za-z]+|\d+")
_LATIN_SUBWORD_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\b)|[A-Z]?[a-z]+")
_ASCII_ALNUM_RE = re.compile(r"^[A-Za-z0-9_]$")
_DOUBLE_CONSONANT_RE = re.compile(r"([bcdfghjklmnpqrstvwxz])\1+")
_EXPLICIT_CORRECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"不是\s*[“\"「]?([A-Za-z0-9\u4e00-\u9fff\-_ ]{2,18})[”\"」]?"
        r"\s*[,，、;； ]*(?:而是|是)\s*[“\"「]?([A-Za-z0-9\u4e00-\u9fff\-_.+ ]{2,24})[”\"」]?"
    ),
    re.compile(
        r"[“\"「]?([A-Za-z0-9\u4e00-\u9fff\-_ ]{2,18})[”\"」]?\s*[,， ]*"
        r"(?:不对|啊不|口误|说错了)\s*[,， ]*(?:是|应该是)?\s*"
        r"[“\"「]?([A-Za-z0-9\u4e00-\u9fff\-_.+ ]{2,24})[”\"」]?"
    ),
    re.compile(
        r"\bnot\s+([A-Za-z0-9\-_ ]{2,20})\s*[,; ]+(?:it'?s|but|i\s+meant)\s+"
        r"([A-Za-z0-9\-_.+ ]{2,24})",
        re.IGNORECASE,
    ),
)
_EXPLICIT_RESTATE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:我是说|说错了[,， ]*是|不对[,， ]*是|也就是|拼作|写作)\s*"
        r"[“\"「]?([A-Za-z0-9\u4e00-\u9fff\-_.+ ]{2,24})[”\"」]?$"
    ),
    re.compile(r"\b(?:i\s+meant|spelled)\s+([A-Za-z0-9\-_.+ ]{2,24})$", re.IGNORECASE),
)

_VOWEL_CHARS = frozenset("aeiouy")
_LETTER_PINYIN_VARIANTS: dict[str, tuple[tuple[str, ...], ...]] = {
    "a": (("ei",), ("a",)),
    "b": (("bi",),),
    "c": (("xi",), ("sei",)),
    "d": (("di",),),
    "e": (("yi",),),
    "f": (("ai", "fu"),),
    "g": (("ji",),),
    "h": (("ei", "chi"),),
    "i": (("ai",),),
    "j": (("jie",),),
    "k": (("kei",),),
    "l": (("ai", "ou"), ("ou",), ("le",)),
    "m": (("ai", "mu"), ("mu",)),
    "n": (("en",),),
    "o": (("ou",),),
    "p": (("pi",),),
    "q": (("kiu",),),
    "r": (("a",), ("er",)),
    "s": (("ai", "si"), ("si",)),
    "t": (("ti",),),
    "u": (("you",),),
    "v": (("wei",), ("vi",)),
    "w": (("da", "bu", "liu"),),
    "x": (("ai", "ke", "si"),),
    "y": (("wai",),),
    "z": (("zei",),),
}
_TECH_STEM_PINYIN: dict[str, tuple[tuple[str, ...], ...]] = {
    "her": (("he",), ("he", "er")),
    "live": (("lai", "fu"), ("li", "fu")),
    "claude": (("ke", "lao", "de"), ("ke", "luo", "de")),
    "cursor": (("ke", "se"), ("ka", "se")),
    "codex": (("kou", "dai", "ke", "si"), ("ke", "de", "ke", "si")),
    "strata": (("si", "te", "la", "ta"), ("si", "zhua", "ta")),
    "qwen": (("qian", "wen"), ("ke", "wen")),
    "deep": (("di", "pu"),),
    "seek": (("xi", "ke"),),
    "open": (("ou", "pen"),),
    "chat": (("qia", "te"), ("cha", "te")),
    "type": (("tai", "pu"),),
    "script": (("si", "ke", "rui", "pu", "te"),),
    "fast": (("fa", "si", "te"),),
    "lang": (("lang",),),
    "ollama": (("ou", "la", "ma"),),
    "gemini": (("jie", "mi", "ni"),),
    "supabase": (("su", "pa", "bei", "si"),),
    "vercel": (("wei", "se", "er"),),
    "docker": (("dao", "ke"), ("duo", "ke")),
    "python": (("pai", "sen"),),
    "rust": (("la", "si", "te"),),
    "swift": (("si", "wei", "fu", "te"),),
}
_CODA_EPENTHETIC_PINYIN: dict[str, str] = {
    "b": "bu",
    "c": "ke",
    "d": "de",
    "f": "fu",
    "g": "ge",
    "k": "ke",
    "l": "er",
    "m": "mu",
    "p": "pu",
    "r": "er",
    "s": "si",
    "t": "te",
    "v": "fu",
    "z": "zi",
}

# Compact fallback homophone skeleton for standalone system Python without pypinyin.
_FALLBACK_CJK_PINYIN: dict[str, str] = {
    "和": "he",
    "荷": "he",
    "河": "he",
    "合": "he",
    "何": "he",
    "赫": "he",
    "来": "lai",
    "莱": "lai",
    "福": "fu",
    "服": "fu",
    "夫": "fu",
    "傅": "fu",
    "扶": "fu",
    "胡": "hu",
    "平": "ping",
    "贫": "ping",
    "萍": "ping",
    "评": "ping",
    "凡": "fan",
    "烦": "fan",
    "人": "ren",
    "修": "xiu",
    "羞": "xiu",
    "仙": "xian",
    "先": "xian",
    "鲜": "xian",
    "传": "zhuan",
    "转": "zhuan",
    "智": "zhi",
    "知": "zhi",
    "致": "zhi",
    "谱": "pu",
    "普": "pu",
    "浦": "pu",
    "清": "qing",
    "青": "qing",
    "轻": "qing",
    "言": "yan",
    "研": "yan",
    "严": "yan",
    "克": "ke",
    "科": "ke",
    "客": "ke",
    "可": "ke",
    "劳": "lao",
    "老": "lao",
    "德": "de",
    "得": "de",
    "迪": "di",
    "滴": "di",
    "西": "xi",
    "希": "xi",
    "建": "jian",
    "见": "jian",
    "件": "jian",
}

_STARTER_ENTRIES: tuple[dict[str, Any], ...] = (
    {
        "id": "e_herlive",
        "canonical": "HerLive",
        "aliases": ["和来福", "荷来福", "her live"],
        "blacklist": [],
        "apps": [],
        "category": "term",
        "pinned": True,
        "phonetic": True,
        "is_snippet": False,
        "boost": 2.0,
        "hits": 0,
        "source": "starter",
    },
    {
        "id": "e_claude",
        "canonical": "Claude",
        "aliases": ["克劳德", "Claud"],
        "blacklist": [],
        "apps": [],
        "category": "term",
        "pinned": True,
        "phonetic": True,
        "is_snippet": False,
        "boost": 1.6,
        "hits": 0,
        "source": "starter",
    },
    {
        "id": "e_deepseek",
        "canonical": "DeepSeek",
        "aliases": ["迪普西克", "deep seek"],
        "blacklist": [],
        "apps": [],
        "category": "term",
        "pinned": False,
        "phonetic": True,
        "is_snippet": False,
        "boost": 1.4,
        "hits": 0,
        "source": "starter",
    },
    {
        "id": "e_typescript",
        "canonical": "TypeScript",
        "aliases": ["type script", "TS类型"],
        "blacklist": [],
        "apps": ["Cursor", "Code", "VS Code", "Terminal"],
        "category": "code",
        "pinned": False,
        "phonetic": True,
        "is_snippet": False,
        "boost": 1.3,
        "hits": 0,
        "source": "starter",
    },
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _emit(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _clean_str(raw: Any, *, max_chars: int = 64, allow_newlines: bool = False) -> str:
    if not isinstance(raw, str):
        raw = str(raw or "")
    if allow_newlines:
        cleaned = "".join(ch for ch in raw if ch == "\n" or ord(ch) >= 32).strip()
        return cleaned[:max_chars]
    cleaned = " ".join("".join(ch for ch in raw if ord(ch) >= 32).split()).strip()
    return cleaned[:max_chars]


def _clean_list(raw: Any, *, max_items: int = 24, exclude: str = "") -> list[str]:
    items: list[Any]
    if isinstance(raw, str):
        items = re.split(r"[|,，\n]+", raw)
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        return []
    out: list[str] = []
    seen_low: set[str] = set()
    excl_low = exclude.strip().lower()
    for item in items:
        clean = _clean_str(item, max_chars=64)
        low = clean.lower()
        if not clean or low in seen_low or (excl_low and clean == exclude):
            continue
        seen_low.add(low)
        out.append(clean)
        if len(out) >= max_items:
            break
    return out


def _fuzzy_pinyin(syllable: str) -> str:
    s = syllable.lower()
    if s.startswith("zh"):
        s = "z" + s[2:]
    elif s.startswith("ch"):
        s = "c" + s[2:]
    elif s.startswith("sh"):
        s = "s" + s[2:]
    elif s.startswith("l"):
        s = "n" + s[1:]
    elif s.startswith("hu"):
        s = "fu" + s[2:]
    elif s.startswith("r"):
        s = "l" + s[1:]
    if s.endswith("iang"):
        s = s[:-4] + "ian"
    elif s.endswith("uang"):
        s = s[:-4] + "uan"
    elif s.endswith("ing"):
        s = s[:-3] + "in"
    elif s.endswith("eng"):
        s = s[:-3] + "en"
    elif s.endswith("ang"):
        s = s[:-3] + "an"
    return s


def _cjk_syllable(ch: str) -> str:
    if _lazy_pinyin is not None and _PypinyinStyle is not None:
        res = _lazy_pinyin(ch, style=_PypinyinStyle.NORMAL, errors="ignore")
        if res and res[0]:
            return res[0].lower()
    return _FALLBACK_CJK_PINYIN.get(ch, ch)


def _english_key(word: str) -> str:
    s = word.lower()
    for src, dst in (
        ("ph", "f"),
        ("wr", "r"),
        ("kn", "n"),
        ("gn", "n"),
        ("wh", "w"),
        ("ck", "k"),
        ("qu", "kw"),
        ("tion", "shun"),
    ):
        s = s.replace(src, dst)
    s = _DOUBLE_CONSONANT_RE.sub(r"\1", s)
    if len(s) >= 4 and s.endswith("e") and s[-2] not in "aeiouy":
        s = s[:-1]
    return s


def _spoken_units(text: str) -> list[tuple[int, int, str, str, str, str]]:
    """Return `(start, end, surface, key, fuzzy_key, script)` units."""
    units: list[tuple[int, int, str, str, str, str]] = []
    for match in _TOKEN_SCAN_RE.finditer(text):
        tok = match.group(0)
        start = match.start()
        if "\u4e00" <= tok[0] <= "\u9fff":
            py = _cjk_syllable(tok)
            units.append((start, match.end(), tok, py, _fuzzy_pinyin(py), "cjk"))
        elif tok[0].isdigit():
            units.append((start, match.end(), tok, tok, tok, "num"))
        else:
            for sub in _LATIN_SUBWORD_RE.finditer(tok):
                sw = sub.group(0)
                ek = _english_key(sw)
                if ek:
                    fk = ek.replace("au", "o").replace("ou", "o").replace("v", "f")
                    units.append((start + sub.start(), start + sub.end(), sw, ek, fk, "latin"))
    return units


def _edit_sim(a: str, b: str) -> float:
    if a == b:
        return 1.0
    m = max(len(a), len(b))
    if m == 0:
        return 1.0
    if abs(len(a) - len(b)) > 2:
        return 0.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            curr.append(min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + (0 if ca == cb else 1)))
        prev = curr
    return 1.0 - (prev[-1] / m)


def _syllabify_english_word(word: str) -> tuple[tuple[str, ...], ...]:
    low = word.lower()
    if low in _TECH_STEM_PINYIN:
        return _TECH_STEM_PINYIN[low]
    if len(low) == 1 and low in _LETTER_PINYIN_VARIANTS:
        return _LETTER_PINYIN_VARIANTS[low]
    s = low
    for src, dst in (
        ("tion", "shen"),
        ("sion", "zhen"),
        ("ture", "che"),
        ("ph", "f"),
        ("ck", "k"),
        ("qu", "ku"),
        ("wh", "w"),
        ("wr", "r"),
        ("kn", "n"),
    ):
        s = s.replace(src, dst)
    s = _DOUBLE_CONSONANT_RE.sub(r"\1", s)
    if len(s) >= 4 and s.endswith("e") and s[-2] not in _VOWEL_CHARS:
        s = s[:-2] + "er" if (s.endswith("le") and s[-3] not in _VOWEL_CHARS) else s[:-1]

    syllables: list[str] = []
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if ch == "x":
            syllables.extend(("ke", "si"))
            i += 1
            continue
        onset = ""
        if ch not in _VOWEL_CHARS:
            if s[i : i + 2] in ("sh", "ch", "zh", "th"):
                dig = s[i : i + 2]
                onset = "s" if dig == "th" else dig
                i += 2
            else:
                onset = "k" if ch == "c" and s[i + 1 : i + 2] not in ("e", "i", "y") else ch
                onset = {"c": "s", "v": "w", "r": "l"}.get(onset, onset)
                i += 1
            if i >= n or s[i] not in _VOWEL_CHARS:
                syllables.append(_CODA_EPENTHETIC_PINYIN.get(onset, onset + "e"))
                continue
        v_start = i
        while i < n and s[i] in _VOWEL_CHARS:
            i += 1
        v_raw = s[v_start:i]
        if i < n and s[i] == "r" and (i + 1 == n or s[i + 1] not in _VOWEL_CHARS):
            i += 1
            nucleus = "a" if v_raw == "a" else ("e" if onset else "er")
        elif v_raw in ("ee", "ea", "ie", "i", "y"):
            nucleus = "i"
        elif v_raw in ("ai", "ay", "ei", "ey"):
            nucleus = "ei"
        elif v_raw in ("oa", "ow", "o"):
            nucleus = "ou" if v_raw in ("oa", "ow") else "o"
        elif v_raw in ("au", "aw", "ou"):
            nucleus = "ao"
        elif v_raw in ("oo", "u"):
            nucleus = "u"
        else:
            nucleus = "a" if v_raw == "a" else "e"
        nasal = ""
        if i < n and s[i] == "n":
            if i + 1 < n and s[i + 1] == "g" and (i + 2 == n or s[i + 2] not in _VOWEL_CHARS):
                nasal = "ng"
                i += 2
            elif i + 1 == n or s[i + 1] not in _VOWEL_CHARS:
                nasal = "n"
                i += 1
        if nasal:
            rime = (
                ("ing" if nasal == "ng" else "in")
                if nucleus == "i"
                else ("ong" if nasal == "ng" else "un")
                if nucleus in ("u", "o")
                else ("eng" if nasal == "ng" else "en")
                if nucleus in ("e", "ei")
                else ("ang" if nasal == "ng" else "an")
            )
        else:
            rime = nucleus
        syllables.append(onset + rime)
    return (tuple(syllables),) if syllables else ()


def _project_cross_script_units(
    surface: str,
) -> list[list[tuple[int, int, str, str, str, str]]]:
    if not any("A" <= c <= "Z" or "a" <= c <= "z" for c in surface):
        return []
    seg_opts: list[list[list[tuple[int, int, str, str, str, str]]]] = []
    for match in _TOKEN_SCAN_RE.finditer(surface):
        tok = match.group(0)
        if "\u4e00" <= tok[0] <= "\u9fff":
            py = _cjk_syllable(tok)
            seg_opts.append([[(0, 0, tok, py, _fuzzy_pinyin(py), "cjk")]])
        elif tok[0].isdigit():
            seg_opts.append([[(0, 0, tok, tok, tok, "num")]])
        else:
            for sub in _LATIN_SUBWORD_RE.finditer(tok):
                sw = sub.group(0)
                opts: list[list[tuple[int, int, str, str, str, str]]] = []
                if (sw.isupper() and 2 <= len(sw) <= 5) or len(sw) == 1:
                    choices = [_LETTER_PINYIN_VARIANTS.get(c.lower(), ((c.lower(),),)) for c in sw]
                    for combo in itertools.islice(itertools.product(*choices), 2):
                        flat = [
                            (0, 0, syl, syl, _fuzzy_pinyin(syl), "cjk")
                            for grp in combo
                            for syl in grp
                        ]
                        if flat:
                            opts.append(flat)
                    ek = _english_key(sw) or sw.lower()
                    opts.append([(0, 0, sw, ek, ek, "latin")])
                    if len(sw) >= 2:
                        opts.append([(0, 0, c, c.lower(), c.lower(), "latin") for c in sw])
                else:
                    for py_seq in _syllabify_english_word(sw)[:2]:
                        cjk_u = [(0, 0, syl, syl, _fuzzy_pinyin(syl), "cjk") for syl in py_seq]
                        if cjk_u:
                            opts.append(cjk_u)
                    ek = _english_key(sw) or sw.lower()
                    opts.append([(0, 0, sw, ek, ek, "latin")])
                seg_opts.append(opts)
    if not seg_opts or len(seg_opts) > 6:
        return []
    out: list[list[tuple[int, int, str, str, str, str]]] = []
    seen: set[tuple[tuple[str, str], ...]] = set()
    for prod in itertools.product(*seg_opts):
        merged = [u for chunk in prod for u in chunk]
        if len(merged) < 2 or all(u[5] == "latin" for u in merged):
            continue
        sig = tuple((u[5], u[3]) for u in merged)
        if sig not in seen:
            seen.add(sig)
            out.append(merged)
            if len(out) >= 6:
                break
    return out


def _phrase_phonetic_similarity(left: str, right: str) -> float:
    u_left = _spoken_units(left)
    if not u_left:
        return 0.0
    right_candidates = [_spoken_units(right), *_project_cross_script_units(right)]
    left_candidates = [u_left, *_project_cross_script_units(left)]
    best = 0.0
    for cand_l in left_candidates:
        for cand_r in right_candidates:
            if not cand_l or not cand_r or len(cand_l) != len(cand_r):
                continue
            total = 0.0
            ok = True
            for (_, _, _, k1, f1, s1), (_, _, _, k2, f2, s2) in zip(
                cand_l, cand_r, strict=True
            ):
                if s1 != s2:
                    ok = False
                    break
                if k1 == k2:
                    sim = 1.0
                elif f1 == f2:
                    sim = 0.94 if s1 == "cjk" else 0.92
                else:
                    sim = _edit_sim(f1, f2)
                    if sim < 0.72:
                        ok = False
                        break
                total += sim
            if ok:
                best = max(best, total / len(cand_l))
    return best


def parse_rule_line(line: str) -> dict[str, Any] | None:
    """Parse `Canonical | Alias 1 | Alias 2 ~~~ Blacklist 1 | Blacklist 2 @App1,App2`."""
    clean = line.strip()
    if not clean or clean.startswith("#"):
        return None
    apps: list[str] = []
    app_match = re.search(r"\s+@([A-Za-z0-9\u4e00-\u9fff ,._\-]+)$", clean)
    if app_match:
        apps = _clean_list(app_match.group(1), max_items=16)
        clean = clean[: app_match.start()].strip()

    if "~~~" in clean:
        head_part, black_part = clean.split("~~~", 1)
    else:
        head_part, black_part = clean, ""

    parts = [p.strip() for p in re.split(r"[|\t]+", head_part) if p.strip()]
    if not parts:
        return None
    canonical = _clean_str(parts[0], max_chars=64)
    if not canonical:
        return None
    aliases = _clean_list(parts[1:], max_items=24, exclude=canonical)
    blacklist = _clean_list(re.split(r"[|\t,，]+", black_part), max_items=16)
    return {
        "canonical": canonical,
        "aliases": aliases,
        "blacklist": blacklist,
        "apps": apps,
    }


class DictionaryWorker:
    def __init__(self) -> None:
        self.plugin_id = "herlive.personal-dictionary"
        self.locale = "en"
        self.data_dir: Path | None = None
        self.settings: dict[str, Any] = {
            "phonetic_correction": True,
            "auto_learn_mode": "suggest",
            "auto_promote_threshold": 2,
            "seed_starter_terms": True,
        }
        self.permissions: set[str] = set()
        self.entries: list[dict[str, Any]] = []
        self.candidates: list[dict[str, Any]] = []
        self.dismissed_pairs: set[str] = set()
        self.foreground = ""
        self.screen_hotwords: list[str] = []
        self.verified_targets: list[str] = []
        self._last_user_turn: tuple[str, int] | None = None
        self._last_test: dict[str, Any] | None = None

    def _store_path(self) -> Path | None:
        if self.data_dir is None:
            return None
        return self.data_dir / "dictionary.json"

    def _load_state(self) -> None:
        path = self._store_path()
        if path is not None and path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    raw_entries = raw.get("entries")
                    if isinstance(raw_entries, list):
                        self.entries = [
                            norm
                            for item in raw_entries[:MAX_ENTRIES]
                            if isinstance(item, dict)
                            and (norm := self._normalize_entry(item)) is not None
                        ]
                    raw_cands = raw.get("candidates")
                    if isinstance(raw_cands, list):
                        self.candidates = [
                            c
                            for c in raw_cands[:MAX_CANDIDATES]
                            if isinstance(c, dict)
                            and isinstance(c.get("canonical"), str)
                            and isinstance(c.get("misheard"), str)
                        ]
                    raw_dismissed = raw.get("dismissed_pairs")
                    if isinstance(raw_dismissed, list):
                        self.dismissed_pairs = {
                            str(x) for x in raw_dismissed[:500] if isinstance(x, str)
                        }
                    return
            except (OSError, ValueError):
                pass

        if bool(self.settings.get("seed_starter_terms", True)):
            now = _now_ms()
            self.entries = [
                {**dict(item), "updated_at_ms": now} for item in _STARTER_ENTRIES
            ]
            self._save_state()

    def _save_state(self) -> None:
        path = self._store_path()
        if path is None:
            return
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.parent / f".dictionary.{secrets.token_hex(6)}.tmp"
        payload = {
            "schema_version": 1,
            "entries": self.entries[:MAX_ENTRIES],
            "candidates": self.candidates[:MAX_CANDIDATES],
            "dismissed_pairs": sorted(self.dismissed_pairs)[:500],
            "updated_at_ms": _now_ms(),
        }
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def _normalize_entry(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        is_snippet = bool(raw.get("is_snippet", False))
        category = str(raw.get("category") or ("snippet" if is_snippet else "term")).strip()
        if category not in ("term", "person", "code", "snippet"):
            category = "term"
        if category == "snippet":
            is_snippet = True
        canonical = _clean_str(
            raw.get("canonical"),
            max_chars=240 if is_snippet else 64,
            allow_newlines=is_snippet,
        )
        if not canonical:
            return None
        aliases = _clean_list(raw.get("aliases"), max_items=24, exclude=canonical)
        if is_snippet and not aliases:
            return None
        blacklist = _clean_list(raw.get("blacklist"), max_items=16)
        apps = _clean_list(raw.get("apps"), max_items=16)
        raw_boost = raw.get("boost", 1.0)
        boost = (
            max(0.1, min(10.0, float(raw_boost)))
            if isinstance(raw_boost, (int, float)) and not isinstance(raw_boost, bool)
            else 1.0
        )
        raw_hits = raw.get("hits", 0)
        hits = max(0, int(raw_hits)) if type(raw_hits) is int else 0
        entry_id = _clean_str(raw.get("id"), max_chars=40) or f"e_{secrets.token_hex(5)}"
        source = str(raw.get("source") or "manual")
        if source not in ("manual", "starter", "imported", "learned"):
            source = "manual"
        return {
            "id": entry_id,
            "canonical": canonical,
            "aliases": aliases,
            "blacklist": blacklist,
            "apps": apps,
            "category": category,
            "pinned": bool(raw.get("pinned", False)),
            "phonetic": bool(raw.get("phonetic", True)) and not is_snippet,
            "is_snippet": is_snippet,
            "boost": round(boost, 2),
            "hits": hits,
            "source": source,
            "updated_at_ms": int(raw.get("updated_at_ms") or _now_ms()),
        }

    def _compile_host_entries(self) -> list[dict[str, Any]]:
        phonetic_global = bool(self.settings.get("phonetic_correction", True))
        out: list[dict[str, Any]] = []
        for entry in self.entries[:MAX_ENTRIES]:
            out.append(
                {
                    "canonical": entry["canonical"],
                    "aliases": list(entry["aliases"]),
                    "blacklist": list(entry["blacklist"]),
                    "apps": list(entry["apps"]),
                    "pinned": bool(entry["pinned"]),
                    "phonetic": bool(entry["phonetic"]) and phonetic_global,
                    "is_snippet": bool(entry["is_snippet"]),
                    "boost": float(entry["boost"]),
                }
            )
        return out

    def _select_active_hotwords(self, foreground: str = "", limit: int = 10) -> list[str]:
        fg_low = foreground.strip().lower()
        ranked: list[tuple[bool, bool, float, int, str]] = []
        for idx, entry in enumerate(self.entries):
            if entry["is_snippet"] or "\n" in entry["canonical"]:
                continue
            canonical = entry["canonical"]
            if not (2 <= len(canonical) <= 24):
                continue
            apps = entry["apps"]
            if apps:
                if not fg_low or not any(a.lower() in fg_low for a in apps):
                    continue
                app_hit = True
            else:
                app_hit = False
            ranked.append((not entry["pinned"], not app_hit, -entry["boost"], idx, canonical))
        ranked.sort()
        out: list[str] = []
        seen: set[str] = set()
        for _, _, _, _, term in ranked:
            low = term.lower()
            if low not in seen:
                seen.add(low)
                out.append(term)
                if len(out) >= limit:
                    break
        return out

    def preview_correction(self, text: str, foreground: str = "") -> str:
        """Run local preview rewrite matching Host `CompiledAsrLexicon` semantics."""
        if not text or not self.entries:
            return text
        fg_low = foreground.strip().lower()
        text_low = text.lower()
        phonetic_global = bool(self.settings.get("phonetic_correction", True))
        spans: list[tuple[int, int, str]] = []

        alias_rules: list[tuple[int, bool, float, re.Pattern[str], str]] = []
        phonetic_targets: list[
            tuple[bool, float, str, list[tuple[int, int, str, str, str, str]]]
        ] = []

        for entry in self.entries:
            apps = entry["apps"]
            if apps and (not fg_low or not any(a.lower() in fg_low for a in apps)):
                continue
            if any(b.lower() in text_low for b in entry["blacklist"]):
                continue
            canonical = entry["canonical"]
            raw_aliases = list(entry["aliases"])
            if (
                not entry["is_snippet"]
                and len(canonical) >= 3
                and canonical.isascii()
                and any(c.isupper() for c in canonical)
            ):
                raw_aliases.append(canonical)
            for al in raw_aliases:
                esc = re.escape(al)
                pre = r"(?<![A-Za-z0-9_])" if _ASCII_ALNUM_RE.match(al[0]) else ""
                suf = r"(?![A-Za-z0-9_])" if _ASCII_ALNUM_RE.match(al[-1]) else ""
                alias_rules.append(
                    (
                        -len(al),
                        not entry["pinned"],
                        -entry["boost"],
                        re.compile(f"{pre}{esc}{suf}", re.IGNORECASE),
                        canonical,
                    )
                )
            if not entry["is_snippet"] and entry["phonetic"] and phonetic_global:
                for surf in (canonical, *entry["aliases"]):
                    u = _spoken_units(surf)
                    if u and not (len(u) == 1 and (u[0][5] != "latin" or len(u[0][2]) < 4)):
                        phonetic_targets.append((entry["pinned"], entry["boost"], canonical, u))
                    for proj_u in _project_cross_script_units(surf):
                        phonetic_targets.append(
                            (entry["pinned"], entry["boost"], canonical, proj_u)
                        )

        alias_rules.sort(key=lambda r: (r[0], r[1], r[2]))
        for _, _, _, pat, canonical in alias_rules:
            for m in pat.finditer(text):
                ms, me = m.start(), m.end()
                if not any(not (me <= s or ms >= e) for s, e, _ in spans):
                    spans.append((ms, me, canonical))

        if phonetic_targets:
            t_units = _spoken_units(text)
            cand_matches: list[tuple[int, float, int, int, str]] = []
            for pinned, boost, canonical, p_units in phonetic_targets:
                w = len(p_units)
                if w > len(t_units):
                    continue
                for i in range(len(t_units) - w + 1):
                    cs, ce = t_units[i][0], t_units[i + w - 1][1]
                    if text[cs:ce] == canonical:
                        continue
                    if any(not (ce <= s or cs >= e) for s, e, _ in spans):
                        continue
                    if any(
                        text[t_units[i + k][1] : t_units[i + k + 1][0]].strip(" -")
                        for k in range(w - 1)
                    ):
                        continue
                    sim = self._score_preview_units(t_units[i : i + w], p_units)
                    if sim > 0.0:
                        prio = sim + (0.015 if pinned else 0.0) + min(0.02, (boost - 1.0) * 0.005)
                        cand_matches.append((-w, -prio, cs, ce, canonical))
            cand_matches.sort()
            for _, _, cs, ce, canonical in cand_matches:
                if not any(not (ce <= s or cs >= e) for s, e, _ in spans):
                    spans.append((cs, ce, canonical))

        if not spans:
            return text
        spans.sort(key=lambda s: s[0])
        out: list[str] = []
        cur = 0
        for s, e, rep in spans:
            if text[s:e] == rep:
                continue
            out.append(text[cur:s])
            out.append(rep)
            cur = e
        if cur == 0:
            return text
        out.append(text[cur:])
        return "".join(out)

    @staticmethod
    def _score_preview_units(
        win: list[tuple[int, int, str, str, str, str]],
        tgt: list[tuple[int, int, str, str, str, str]],
    ) -> float:
        n = len(tgt)
        if n == 1:
            if win[0][5] != "latin" or tgt[0][5] != "latin":
                return 0.0
            if win[0][3] == tgt[0][3]:
                return 1.0
            if len(tgt[0][2]) >= 6:
                sim = _edit_sim(win[0][4], tgt[0][4])
                return sim if sim >= 0.88 else 0.0
            return 0.0
        scores: list[float] = []
        weak = 0
        for u1, u2 in zip(win, tgt, strict=True):
            if u1[5] != u2[5]:
                return 0.0
            if u1[3] == u2[3]:
                sim = 1.0
            elif u1[4] == u2[4]:
                sim = 0.94 if u1[5] == "cjk" else 0.92
            else:
                sim = _edit_sim(u1[4], u2[4])
            if sim < 0.74:
                return 0.0
            if sim < 0.90:
                weak += 1
                if n == 2 or weak > 1:
                    return 0.0
            scores.append(sim)
        avg = sum(scores) / n
        if n == 2:
            all_lat = tgt[0][5] == "latin" and tgt[1][5] == "latin"
            return avg if avg >= (0.90 if all_lat else 0.94) else 0.0
        if scores[0] < 0.90 and scores[-1] < 0.90:
            return 0.0
        return avg if avg >= 0.86 else 0.0

    def push_lexicon_to_host(self) -> None:
        if "asr:lexicon" not in self.permissions and self.permissions:
            return
        _emit(
            {
                "jsonrpc": "2.0",
                "method": "asr.update_lexicon",
                "params": {"entries": self._compile_host_entries()},
            }
        )

    def build_panel_state(
        self,
        action_id: str,
        *,
        export_text: str | None = None,
    ) -> dict[str, Any]:
        is_zh = self.locale.lower().startswith("zh")
        pending_count = len(self.candidates)
        badge = str(pending_count) if pending_count > 0 else ""
        title = (
            ("个人热词库" if action_id == "dictionary" else "通话热词助手")
            if is_zh
            else ("Personal Dictionary" if action_id == "dictionary" else "Quick Hotwords")
        )
        active_hw = self._select_active_hotwords(self.foreground, limit=10)
        data: dict[str, Any] = {
            "entries": self.entries[:500],
            "candidates": self.candidates[:MAX_CANDIDATES],
            "foreground": self.foreground,
            "active_hotwords": active_hw,
            "settings": {
                "phonetic_correction": bool(self.settings.get("phonetic_correction", True)),
                "auto_learn_mode": str(self.settings.get("auto_learn_mode") or "suggest"),
                "auto_promote_threshold": int(self.settings.get("auto_promote_threshold") or 2),
            },
            "stats": {
                "total_entries": len(self.entries),
                "pinned_count": sum(1 for e in self.entries if e["pinned"]),
                "snippet_count": sum(1 for e in self.entries if e["is_snippet"]),
                "pending_candidates": pending_count,
            },
            "last_test": self._last_test,
            "export_text": export_text,
        }
        return {
            "plugin_id": self.plugin_id,
            "action_id": action_id,
            "title": title,
            "badge": badge,
            "blocks": [],
            "data": data,
            "updated_at_ms": _now_ms(),
        }

    def push_panels_to_host(self) -> None:
        if "ui:header_action" not in self.permissions and self.permissions:
            return
        for aid in ("dictionary", "quick-dict"):
            _emit(
                {
                    "jsonrpc": "2.0",
                    "method": "ui.update_panel",
                    "params": self.build_panel_state(aid),
                }
            )

    def _has_existing_mapping(self, canonical: str, misheard: str) -> bool:
        c_low = canonical.strip().lower()
        m_low = misheard.strip().lower()
        if not c_low or not m_low or c_low == m_low:
            return True
        if f"{c_low}::{m_low}" in self.dismissed_pairs:
            return True
        for entry in self.entries:
            if entry["canonical"].lower() == c_low:
                if m_low in {a.lower() for a in entry["aliases"]}:
                    return True
                # Already exact homophone of an existing entry when phonetic is enabled.
                if entry["phonetic"] and _phrase_phonetic_similarity(canonical, misheard) >= 0.99:
                    return True
        return False

    def _record_candidate(
        self,
        *,
        canonical: str,
        misheard: str,
        reason: str,
        sample_text: str,
    ) -> bool:
        mode = str(self.settings.get("auto_learn_mode") or "suggest")
        if mode == "off":
            return False
        clean_can = _clean_str(canonical, max_chars=48)
        clean_mis = _clean_str(misheard, max_chars=48)
        if (
            len(clean_can) < 2
            or len(clean_mis) < 2
            or clean_can == clean_mis
            or self._has_existing_mapping(clean_can, clean_mis)
        ):
            return False

        now = _now_ms()
        fg_app = self.foreground.split(" - ", 1)[0].strip()[:32] if self.foreground else ""
        threshold = max(1, int(self.settings.get("auto_promote_threshold") or 2))

        target_cand: dict[str, Any] | None = None
        for cand in self.candidates:
            if (
                cand["canonical"].lower() == clean_can.lower()
                and cand["misheard"].lower() == clean_mis.lower()
            ):
                cand["count"] = int(cand.get("count") or 1) + 1
                cand["sample_text"] = _clean_str(sample_text, max_chars=80)
                if fg_app:
                    cand["app"] = fg_app
                cand["updated_at_ms"] = now
                target_cand = cand
                break

        if target_cand is None:
            target_cand = {
                "id": f"c_{secrets.token_hex(5)}",
                "canonical": clean_can,
                "misheard": clean_mis,
                "app": fg_app,
                "reason": reason,
                "count": 1,
                "sample_text": _clean_str(sample_text, max_chars=80),
                "updated_at_ms": now,
            }
            self.candidates.insert(0, target_cand)
            del self.candidates[MAX_CANDIDATES:]

        if mode == "auto_promote" and int(target_cand["count"]) >= threshold:
            self._promote_candidate(target_cand["id"], scope_to_app=False)
            return True

        self._save_state()
        self.push_panels_to_host()
        return True

    def _promote_candidate(self, cand_id: str, *, scope_to_app: bool = False) -> bool:
        idx = next((i for i, c in enumerate(self.candidates) if c.get("id") == cand_id), -1)
        if idx < 0:
            return False
        cand = self.candidates.pop(idx)
        canonical = cand["canonical"]
        misheard = cand["misheard"]
        apps = [cand["app"]] if (scope_to_app and cand.get("app")) else []
        self._merge_or_insert_entry(
            {
                "canonical": canonical,
                "aliases": [misheard],
                "blacklist": [],
                "apps": apps,
                "category": "term",
                "pinned": False,
                "phonetic": True,
                "is_snippet": False,
                "boost": 1.3,
                "source": "learned",
            }
        )
        self._save_state()
        self.push_lexicon_to_host()
        self.push_panels_to_host()
        return True

    def _merge_or_insert_entry(self, raw: dict[str, Any]) -> dict[str, Any] | None:
        norm = self._normalize_entry(raw)
        if norm is None:
            return None
        target_id = raw.get("id")
        for idx, existing in enumerate(self.entries):
            if (target_id and existing["id"] == target_id) or (
                not target_id
                and existing["canonical"].lower() == norm["canonical"].lower()
                and existing["is_snippet"] == norm["is_snippet"]
            ):
                if target_id:
                    norm["id"] = existing["id"]
                    norm["hits"] = existing["hits"]
                    self.entries[idx] = norm
                    return norm
                merged_aliases = _clean_list(
                    [*existing["aliases"], *norm["aliases"]],
                    max_items=24,
                    exclude=existing["canonical"],
                )
                merged_black = _clean_list(
                    [*existing["blacklist"], *norm["blacklist"]], max_items=16
                )
                merged_apps = (
                    _clean_list([*existing["apps"], *norm["apps"]], max_items=16)
                    if existing["apps"] and norm["apps"]
                    else existing["apps"]
                )
                existing["aliases"] = merged_aliases
                existing["blacklist"] = merged_black
                existing["apps"] = merged_apps
                existing["updated_at_ms"] = _now_ms()
                return existing
        self.entries.insert(0, norm)
        del self.entries[MAX_ENTRIES:]
        return norm

    def _mine_self_correction(self, text: str, now_ms: int) -> None:
        for pat in _EXPLICIT_CORRECTION_PATTERNS:
            m = pat.search(text)
            if m:
                misheard = m.group(1).strip()
                canonical = m.group(2).strip()
                self._record_candidate(
                    canonical=canonical,
                    misheard=misheard,
                    reason="self_correction",
                    sample_text=text,
                )
                return

        prev = self._last_user_turn
        if prev is None or (now_ms - prev[1]) > _SELF_CORRECTION_WINDOW_MS:
            return
        prev_text = prev[0]
        if prev_text == text:
            return

        for pat in _EXPLICIT_RESTATE_PATTERNS:
            m = pat.search(text)
            if m:
                canonical = m.group(1).strip()
                self._align_entity_against_utterance(
                    canonical, prev_text, reason="self_correction"
                )
                return

        # Detect consecutive re-utterances sharing a context frame ("打开和来福" -> "打开HerLive").
        if 3 <= len(prev_text) <= 40 and 3 <= len(text) <= 44:
            p_len = 0
            max_p = min(len(prev_text), len(text))
            while p_len < max_p and prev_text[p_len] == text[p_len]:
                p_len += 1
            s_len = 0
            while (
                s_len < (max_p - p_len)
                and prev_text[len(prev_text) - 1 - s_len] == text[len(text) - 1 - s_len]
            ):
                s_len += 1
            if p_len + s_len >= 2:
                old_mid = prev_text[p_len : len(prev_text) - s_len].strip(" ，,。.")
                new_mid = text[p_len : len(text) - s_len].strip(" ，,。.")
                if 2 <= len(old_mid) <= 16 and 2 <= len(new_mid) <= 20 and old_mid != new_mid:
                    sim = _phrase_phonetic_similarity(old_mid, new_mid)
                    cross_script = any("\u4e00" <= c <= "\u9fff" for c in old_mid) and any(
                        "A" <= c <= "Z" or "a" <= c <= "z" for c in new_mid
                    )
                    if sim >= 0.72 or cross_script:
                        self._record_candidate(
                            canonical=new_mid,
                            misheard=old_mid,
                            reason="self_correction",
                            sample_text=f"{prev_text} -> {text}",
                        )

    def _align_entity_against_utterance(
        self, entity: str, utterance: str, *, reason: str = "screen_entity"
    ) -> bool:
        clean_ent = entity.strip()
        if not (2 <= len(clean_ent) <= 18) or clean_ent.lower() in utterance.lower():
            return False
        utt_units = _spoken_units(utterance)
        if not utt_units:
            return False
        ent_variants = [_spoken_units(clean_ent), *_project_cross_script_units(clean_ent)]
        best: tuple[float, str] | None = None
        for ent_units in ent_variants:
            if len(ent_units) < 2 or len(ent_units) > len(utt_units):
                continue
            w = len(ent_units)
            threshold = 0.88 if w == 2 else 0.84
            for i in range(len(utt_units) - w + 1):
                if any(
                    utterance[utt_units[i + k][1] : utt_units[i + k + 1][0]].strip(" -")
                    for k in range(w - 1)
                ):
                    continue
                cs, ce = utt_units[i][0], utt_units[i + w - 1][1]
                span_text = utterance[cs:ce].strip()
                if span_text == clean_ent or len(span_text) < 2:
                    continue
                sim = DictionaryWorker._score_preview_units(utt_units[i : i + w], ent_units)
                if sim >= threshold and (best is None or sim > best[0]):
                    best = (sim, span_text)
        if best is not None:
            return self._record_candidate(
                canonical=clean_ent,
                misheard=best[1],
                reason=reason,
                sample_text=utterance,
            )
        return False

    def handle_hook(self, hook: str, payload: dict[str, Any]) -> dict[str, Any]:
        if hook == "onViewChanged":
            fg = payload.get("foreground")
            self.foreground = str(fg).strip() if isinstance(fg, str) else ""
            raw_hw = payload.get("hotwords")
            if isinstance(raw_hw, list):
                self.screen_hotwords = [
                    str(x).strip() for x in raw_hw[:20] if isinstance(x, str) and str(x).strip()
                ]
            if self._last_user_turn is not None:
                last_utt, last_ts = self._last_user_turn
                if (_now_ms() - last_ts) <= 20_000:
                    fg_tokens = [
                        p.strip()
                        for p in re.split(r"[\s\-—|:·/]+", self.foreground)
                        if len(p.strip()) >= 2
                    ]
                    for ent in (*fg_tokens[:4], *self.screen_hotwords[:8]):
                        self._align_entity_against_utterance(
                            ent, last_utt, reason="screen_entity"
                        )
            self.push_panels_to_host()
            return {"ok": True}

        if hook == "onTranscriptUpdate":
            if payload.get("role") != "user":
                return {"ok": True}
            text = _clean_str(payload.get("text"), max_chars=200)
            if not text:
                return {"ok": True}
            fg = payload.get("foreground")
            if isinstance(fg, str) and fg.strip():
                self.foreground = fg.strip()
            now_ms = _now_ms()
            self._mine_self_correction(text, now_ms)
            for entity in (*self.verified_targets, *self.screen_hotwords):
                self._align_entity_against_utterance(entity, text, reason="screen_entity")
            self._last_user_turn = (text, now_ms)
            return {"ok": True}

        if hook == "onTurnBoundary":
            fg = payload.get("foreground")
            if isinstance(fg, str):
                self.foreground = fg.strip()
            raw_targets = payload.get("verified_targets")
            if isinstance(raw_targets, list):
                self.verified_targets = [
                    str(t).strip()
                    for t in raw_targets[:16]
                    if isinstance(t, str) and str(t).strip()
                ]
                if self._last_user_turn is not None:
                    last_utt = self._last_user_turn[0]
                    for target in self.verified_targets:
                        self._align_entity_against_utterance(
                            target, last_utt, reason="screen_entity"
                        )
            return {"ok": True}

        return {"ok": True}

    def export_entries(self, fmt: str = "lines") -> str:
        if fmt == "json":
            clean = [
                {
                    "canonical": e["canonical"],
                    "aliases": e["aliases"],
                    "blacklist": e["blacklist"],
                    "apps": e["apps"],
                    "category": e["category"],
                    "pinned": e["pinned"],
                    "phonetic": e["phonetic"],
                    "is_snippet": e["is_snippet"],
                }
                for e in self.entries
            ]
            return json.dumps(clean, ensure_ascii=False, indent=2)

        lines: list[str] = [
            "# Personal Dictionary (Target | Alias 1 | Alias 2 ~~~ Blacklist 1 | Blacklist 2 @App)"
        ]
        for e in self.entries:
            if e["is_snippet"]:
                continue
            head = " | ".join([e["canonical"], *e["aliases"]])
            if e["blacklist"]:
                head = f"{head} ~~~ {' | '.join(e['blacklist'])}"
            if e["apps"]:
                head = f"{head} @{','.join(e['apps'])}"
            lines.append(head)
        return "\n".join(lines) + "\n"

    def import_entries(self, raw_text: str, *, replace: bool = False) -> int:
        stripped = raw_text.strip()
        if not stripped:
            return 0
        parsed_items: list[dict[str, Any]] = []
        if stripped.startswith("[") or stripped.startswith("{"):
            loaded = json.loads(stripped)
            raw_list = (
                loaded.get("entries", [])
                if isinstance(loaded, dict)
                else loaded
                if isinstance(loaded, list)
                else []
            )
            for item in raw_list:
                if isinstance(item, dict):
                    parsed_items.append({**item, "source": "imported"})
        else:
            for line in stripped.splitlines():
                rule = parse_rule_line(line)
                if rule is not None:
                    parsed_items.append({**rule, "source": "imported"})

        if not parsed_items:
            return 0
        if replace:
            self.entries.clear()
        added = 0
        for item in parsed_items:
            if self._merge_or_insert_entry(item) is not None:
                added += 1
        self._save_state()
        self.push_lexicon_to_host()
        self.push_panels_to_host()
        return added

    def handle_ui_action(
        self, action_id: str, event: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        export_out: str | None = None

        if event in ("open", "refresh"):
            return self.build_panel_state(action_id)

        if event == "upsert_entry":
            raw_line = payload.get("raw_line")
            if isinstance(raw_line, str) and raw_line.strip():
                parsed = parse_rule_line(raw_line)
                if parsed is not None:
                    if payload.get("scope_current_app") and self.foreground:
                        fg_app = self.foreground.split(" - ", 1)[0].strip()
                        if fg_app and fg_app not in parsed["apps"]:
                            parsed["apps"].append(fg_app)
                    self._merge_or_insert_entry({**parsed, "source": "manual"})
            else:
                self._merge_or_insert_entry({**payload, "source": "manual"})
            self._save_state()
            self.push_lexicon_to_host()
            self.push_panels_to_host()

        elif event == "delete_entry":
            target_id = str(payload.get("id") or "")
            self.entries = [e for e in self.entries if e["id"] != target_id]
            self._save_state()
            self.push_lexicon_to_host()
            self.push_panels_to_host()

        elif event == "toggle_pin":
            target_id = str(payload.get("id") or "")
            for entry in self.entries:
                if entry["id"] == target_id:
                    entry["pinned"] = not entry["pinned"]
                    entry["updated_at_ms"] = _now_ms()
                    break
            self._save_state()
            self.push_lexicon_to_host()
            self.push_panels_to_host()

        elif event == "approve_candidate":
            cand_id = str(payload.get("id") or "")
            scope_app = bool(payload.get("scope_to_app", False))
            self._promote_candidate(cand_id, scope_to_app=scope_app)

        elif event == "approve_all_candidates":
            ids = [str(c["id"]) for c in list(self.candidates)]
            for cid in ids:
                self._promote_candidate(cid, scope_to_app=False)

        elif event == "dismiss_candidate":
            cand_id = str(payload.get("id") or "")
            remaining: list[dict[str, Any]] = []
            for cand in self.candidates:
                if cand.get("id") == cand_id:
                    pair_key = f"{cand['canonical'].lower()}::{cand['misheard'].lower()}"
                    self.dismissed_pairs.add(pair_key)
                else:
                    remaining.append(cand)
            self.candidates = remaining
            self._save_state()
            self.push_panels_to_host()

        elif event == "import_text":
            text = str(payload.get("text") or "")
            replace = bool(payload.get("replace", False))
            self.import_entries(text, replace=replace)

        elif event == "export_text":
            fmt = str(payload.get("format") or "lines")
            export_out = self.export_entries("json" if fmt == "json" else "lines")

        elif event == "test_preview":
            sample = _clean_str(payload.get("text"), max_chars=240)
            fg = _clean_str(payload.get("foreground") or self.foreground, max_chars=64)
            rewritten = self.preview_correction(sample, foreground=fg)
            self._last_test = {
                "input": sample,
                "output": rewritten,
                "changed": rewritten != sample,
                "foreground": fg,
                "active_hotwords": self._select_active_hotwords(fg, limit=10),
            }

        return self.build_panel_state(action_id, export_text=export_out)

    def handle_request(self, method: str, params: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Return `(result, should_broadcast_boot)`."""
        if method == "initialize":
            self.plugin_id = str(params.get("plugin_id") or self.plugin_id)
            raw_loc = params.get("locale")
            if isinstance(raw_loc, str) and raw_loc.strip():
                self.locale = raw_loc.strip()
            raw_dir = params.get("data_dir")
            if isinstance(raw_dir, str) and raw_dir.strip():
                self.data_dir = Path(raw_dir)
            raw_settings = params.get("settings")
            if isinstance(raw_settings, dict):
                self.settings.update(raw_settings)
            raw_perms = params.get("permissions")
            if isinstance(raw_perms, list):
                self.permissions = {str(p) for p in raw_perms if isinstance(p, str)}
            self._load_state()
            return (
                {
                    "ok": True,
                    "plugin_id": self.plugin_id,
                    "entry_count": len(self.entries),
                },
                True,
            )

        if method == "hook.invoke":
            hook = str(params.get("hook") or "")
            payload = params.get("payload")
            return (
                self.handle_hook(hook, payload if isinstance(payload, dict) else {}),
                False,
            )

        if method == "ui.action":
            action_id = str(params.get("action_id") or "dictionary")
            event = str(params.get("event") or "refresh")
            payload = params.get("payload")
            return (
                self.handle_ui_action(
                    action_id, event, payload if isinstance(payload, dict) else {}
                ),
                False,
            )

        if method == "shutdown":
            return {"ok": True}, False

        raise ValueError(f"Unsupported method: {method!r}")


def main() -> int:
    worker = DictionaryWorker()
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params")
        clean_params = params if isinstance(params, dict) else {}
        if not method:
            continue
        try:
            result, push_boot = worker.handle_request(method, clean_params)
            if req_id is not None:
                _emit({"jsonrpc": "2.0", "id": req_id, "result": result})
            if push_boot:
                worker.push_lexicon_to_host()
                worker.push_panels_to_host()
            if method == "shutdown":
                return 0
        except Exception as exc:
            if req_id is not None:
                _emit(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32000, "message": str(exc)},
                    }
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
