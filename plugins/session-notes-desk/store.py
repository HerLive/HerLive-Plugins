"""Atomic JSON persistence, localized templates, and Markdown export for Session Notes & Actions.

Pure Python 3.11+ stdlib module. Keeps persisted notes and action items crash-safe on disk while
enforcing HerLive's 256 KB `PluginPanelState.data` ceiling.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

STORAGE_FILENAME = "notes_desk.json"
STORAGE_SCHEMA_VERSION = 1

ALLOWED_TEMPLATES: tuple[str, ...] = (
    "meeting_minutes",
    "research_log",
    "standup_brief",
    "blank",
)
ALLOWED_PRIORITIES: tuple[str, ...] = ("low", "medium", "high")

MAX_NOTES = 200
MAX_ACTIONS = 400
MAX_TITLE_CHARS = 160
MAX_BODY_CHARS = 24_000
MAX_TAGS_PER_NOTE = 12
MAX_TAG_CHARS = 32
MAX_ACTION_TITLE_CHARS = 240
MAX_OWNER_CHARS = 64
MAX_DUE_CHARS = 48
MAX_TRANSCRIPT_FEED = 80
MAX_HOST_NOTES = 50
MAX_FEED_TEXT_CHARS = 500
MAX_NOTICE_CHARS = 240
MAX_PANEL_DATA_BYTES = 220_000
MAX_EXTERNAL_EVENT_CHARS = 2_000

_SLUG_UNSAFE_RE = re.compile(r"[^a-z0-9]+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*$")


def now_ms() -> int:
    return int(time.time() * 1000)


def is_zh_locale(locale: str) -> bool:
    return locale.strip().lower().startswith("zh")


def _clean_single_line(raw: Any, *, max_chars: int) -> str:
    text = str(raw or "")
    cleaned = "".join(
        ch if (ch == " " or (ord(ch) >= 32 and not ch.isspace())) else " " for ch in text
    )
    return " ".join(cleaned.split())[:max_chars].strip()


def _clean_multiline(raw: Any, *, max_chars: int) -> str:
    text = str(raw or "").replace("\r\n", "\n").replace("\r", "\n")
    cleaned = "".join(ch for ch in text if ch in ("\n", "\t") or ord(ch) >= 32)
    return cleaned[:max_chars]


def _normalize_tags(raw: Any) -> list[str]:
    if isinstance(raw, str):
        parts = re.split(r"[,，]", raw)
    elif isinstance(raw, list):
        parts = [str(item) for item in raw]
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        tag = _clean_single_line(part, max_chars=MAX_TAG_CHARS)
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(tag)
        if len(out) >= MAX_TAGS_PER_NOTE:
            break
    return out


def _normalize_priority(raw: Any) -> str:
    candidate = str(raw or "medium").strip().lower()
    return candidate if candidate in ALLOWED_PRIORITIES else "medium"


def _template_spec(template_id: str, locale: str) -> tuple[str, list[str], str]:
    zh = is_zh_locale(locale)
    tid = template_id if template_id in ALLOWED_TEMPLATES else "meeting_minutes"
    if tid == "meeting_minutes":
        if zh:
            return (
                "会议纪要",
                ["meeting"],
                (
                    "## 会议背景与参会人\n\n- \n\n## 讨论要点\n\n- \n\n"
                    "## 关键结论\n\n- \n\n## 后续跟进\n\n- "
                ),
            )
        return (
            "Meeting Minutes",
            ["meeting"],
            (
                "## Context & Attendees\n\n- \n\n## Key Discussion\n\n- \n\n"
                "## Decisions\n\n- \n\n## Follow-ups\n\n- "
            ),
        )
    if tid == "research_log":
        if zh:
            return (
                "调研记录",
                ["research"],
                (
                    "## 研究问题\n\n- \n\n## 关键发现与依据\n\n- \n\n"
                    "## 待确认事项\n\n- \n\n## 下一步验证\n\n- "
                ),
            )
        return (
            "Research Log",
            ["research"],
            (
                "## Question & Scope\n\n- \n\n## Findings & Evidence\n\n- \n\n"
                "## Open Questions\n\n- \n\n## Next Steps\n\n- "
            ),
        )
    if tid == "standup_brief":
        if zh:
            return (
                "站会简报",
                ["standup"],
                "## 已完成\n\n- \n\n## 今日重点\n\n- \n\n## 阻塞与风险\n\n- ",
            )
        return (
            "Standup Brief",
            ["standup"],
            "## Completed\n\n- \n\n## Today's Focus\n\n- \n\n## Blockers & Risks\n\n- ",
        )
    return ("未命名笔记" if zh else "Untitled Note", [], "")


def _starter_note_spec(locale: str) -> tuple[str, list[str], str]:
    if is_zh_locale(locale):
        return (
            "欢迎使用会话纪要工作台",
            ["meeting", "welcome"],
            (
                "## 使用指南\n\n"
                "- 在左侧创建或切换会话纪要，支持会议纪要、调研记录、站会简报与空白模板。\n"
                "- 通话中点击拉取转写，即可将实时对话摘录一键插入当前纪要。\n"
                "- 在右侧记录可执行待办、指定负责人与截止时间，"
                "并随时一键导出 Markdown 或回传通话摘要。"
            ),
        )
    return (
        "Welcome to Session Notes & Actions",
        ["meeting", "welcome"],
        (
            "## Getting Started\n\n"
            "- Create structured notes from templates "
            "(Meeting Minutes, Research Log, Standup Brief, or Blank).\n"
            "- Pull live call transcripts and append key excerpts directly into the active note.\n"
            "- Track checkable action items with owners, priorities, and due dates, "
            "then export clean Markdown or send a brief back to your live call."
        ),
    )


def _format_iso_utc(ts_ms: int) -> str:
    if ts_ms <= 0:
        return ""
    # Use timezone.utc instead of dt.UTC for macOS system python3 (3.9) compatibility.
    stamp = dt.datetime.fromtimestamp(ts_ms / 1000.0, tz=dt.timezone.utc)  # noqa: UP017
    return stamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def _yaml_quote(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{escaped}"'


def _safe_markdown_filename(title: str, note_id: str) -> str:
    slug = _SLUG_UNSAFE_RE.sub("-", title.lower()).strip("-")[:48].strip("-")
    suffix = note_id.removeprefix("note_")[:8] or "note"
    if not slug:
        return f"session-note-{suffix}.md"
    return f"{slug}.md"


def _append_under_heading(body: str, content: str, heading: str) -> str:
    clean_heading = _clean_single_line(heading.lstrip("#").strip(), max_chars=120)
    if not clean_heading:
        return f"{body.rstrip()}\n\n{content}" if body.strip() else content

    if not body.strip():
        return f"## {clean_heading}\n\n{content}"

    lines = body.split("\n")
    target_lower = clean_heading.lower()
    match_idx: int | None = None
    match_level = 2

    for idx, line in enumerate(lines):
        m = _HEADING_RE.match(line.strip())
        if m and m.group(2).strip().lower() == target_lower:
            match_idx = idx
            match_level = len(m.group(1))
            break

    if match_idx is None:
        return f"{body.rstrip()}\n\n## {clean_heading}\n\n{content}"

    insert_at = len(lines)
    for idx in range(match_idx + 1, len(lines)):
        m = _HEADING_RE.match(lines[idx].strip())
        if m and len(m.group(1)) <= match_level:
            insert_at = idx
            break

    # Trim trailing blank lines inside the matched section so insertion stays tidy.
    before = lines[:insert_at]
    while before and not before[-1].strip():
        before.pop()
    after = lines[insert_at:]

    rebuilt = "\n".join(before) + "\n\n" + content
    if after:
        rebuilt += "\n\n" + "\n".join(after)
    return rebuilt


def _format_action_line(action: dict[str, Any]) -> str:
    checkbox = "[x]" if action["done"] else "[ ]"
    meta_parts: list[str] = []
    if action["owner"]:
        meta_parts.append(f"@{action['owner']}")
    if action["priority"]:
        meta_parts.append(action["priority"])
    if action["due"]:
        meta_parts.append(f"due {action['due']}")
    suffix = f" ({' · '.join(meta_parts)})" if meta_parts else ""
    return f"- {checkbox} {action['title']}{suffix}"


def _json_size_bytes(obj: Any) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _fit_panel_data(data: dict[str, Any], max_bytes: int = MAX_PANEL_DATA_BYTES) -> dict[str, Any]:
    """Ensure `PluginPanelState.data` stays safely beneath HerLive's 256 KB wire cap."""
    if _json_size_bytes(data) <= max_bytes:
        return data

    trimmed = json.loads(json.dumps(data, ensure_ascii=False))
    if isinstance(trimmed.get("last_export"), dict):
        md = str(trimmed["last_export"].get("markdown") or "")
        if len(md) > 16_000:
            trimmed["last_export"]["markdown"] = md[:16_000] + "\n..."
        if _json_size_bytes(trimmed) > max_bytes:
            trimmed["last_export"] = None

    if _json_size_bytes(trimmed) > max_bytes:
        trimmed["transcript_feed"] = list(trimmed.get("transcript_feed") or [])[-20:]
        trimmed["host_notes"] = list(trimmed.get("host_notes") or [])[-15:]

    if _json_size_bytes(trimmed) > max_bytes:
        active_id = trimmed.get("active_note_id")
        for note in trimmed.get("notes") or []:
            if note.get("id") != active_id and len(str(note.get("body") or "")) > 1_200:
                note["body"] = str(note["body"])[:1_200] + "\n..."
                if _json_size_bytes(trimmed) <= max_bytes:
                    break

    if _json_size_bytes(trimmed) > max_bytes:
        for note in trimmed.get("notes") or []:
            body = str(note.get("body") or "")
            if len(body) > 4_000:
                note["body"] = body[:4_000] + "\n..."
                if _json_size_bytes(trimmed) <= max_bytes:
                    break

    return trimmed


class NotesDeskStore:
    """In-memory state + atomic JSON persistence for `herlive.session-notes-desk`."""

    def __init__(
        self,
        *,
        data_dir: str | Path | None = None,
        locale: str = "en",
        default_template: str = "meeting_minutes",
        default_owner: str = "",
    ) -> None:
        self._locale = locale or "en"
        self._default_template = (
            default_template if default_template in ALLOWED_TEMPLATES else "meeting_minutes"
        )
        self._default_owner = _clean_single_line(default_owner, max_chars=MAX_OWNER_CHARS)
        self._path: Path | None = (
            Path(data_dir) / STORAGE_FILENAME if data_dir and str(data_dir).strip() else None
        )

        self._active_note_id: str | None = None
        self._notes: list[dict[str, Any]] = []
        self._actions: list[dict[str, Any]] = []
        self._session_meta: dict[str, Any] = {
            "live": False,
            "session_id": None,
            "active_surface": "cua_driver",
        }
        self._transcript_feed: list[dict[str, Any]] = []
        self._host_notes: list[dict[str, Any]] = []
        self._last_export: dict[str, str] | None = None
        self._notice: str = ""

        self._load_or_seed()

    @property
    def locale(self) -> str:
        return self._locale

    @property
    def storage_path(self) -> Path | None:
        return self._path

    def configure(
        self,
        *,
        locale: str | None = None,
        default_template: str | None = None,
        default_owner: str | None = None,
    ) -> None:
        if locale is not None and locale.strip():
            self._locale = locale.strip()
        if default_template is not None and default_template in ALLOWED_TEMPLATES:
            self._default_template = default_template
        if default_owner is not None:
            self._default_owner = _clean_single_line(default_owner, max_chars=MAX_OWNER_CHARS)

    def _load_or_seed(self) -> None:
        loaded = False
        if self._path is not None and self._path.is_file():
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                sys.stderr.write(f"[session-notes-desk] Failed to load {self._path}: {exc}\n")
                sys.stderr.flush()
            else:
                if isinstance(raw, dict) and isinstance(raw.get("notes"), list):
                    self._hydrate_from_dict(raw)
                    loaded = True

        if not loaded:
            title, tags, body = _starter_note_spec(self._locale)
            ts = now_ms()
            starter = {
                "id": f"note_{uuid.uuid4().hex[:12]}",
                "title": title,
                "body": body,
                "tags": tags,
                "pinned": False,
                "created_at_ms": ts,
                "updated_at_ms": ts,
            }
            self._notes = [starter]
            self._actions = []
            self._active_note_id = starter["id"]
            self._save()

    def _hydrate_from_dict(self, raw: dict[str, Any]) -> None:
        notes: list[dict[str, Any]] = []
        seen_notes: set[str] = set()
        for item in raw.get("notes") or []:
            if not isinstance(item, dict):
                continue
            nid = _clean_single_line(item.get("id"), max_chars=48)
            if not nid or nid in seen_notes:
                continue
            seen_notes.add(nid)
            created = int(item.get("created_at_ms") or 0)
            updated = int(item.get("updated_at_ms") or created)
            notes.append(
                {
                    "id": nid,
                    "title": _clean_single_line(item.get("title"), max_chars=MAX_TITLE_CHARS)
                    or ("未命名笔记" if is_zh_locale(self._locale) else "Untitled Note"),
                    "body": _clean_multiline(item.get("body"), max_chars=MAX_BODY_CHARS),
                    "tags": _normalize_tags(item.get("tags")),
                    "pinned": bool(item.get("pinned", False)),
                    "created_at_ms": created,
                    "updated_at_ms": updated,
                }
            )
            if len(notes) >= MAX_NOTES:
                break

        actions: list[dict[str, Any]] = []
        seen_actions: set[str] = set()
        for item in raw.get("actions") or []:
            if not isinstance(item, dict):
                continue
            aid = _clean_single_line(item.get("id"), max_chars=48)
            title = _clean_single_line(item.get("title"), max_chars=MAX_ACTION_TITLE_CHARS)
            if not aid or not title or aid in seen_actions:
                continue
            seen_actions.add(aid)
            done = bool(item.get("done", False))
            raw_completed = item.get("completed_at_ms")
            completed_ms = (
                int(raw_completed)
                if done
                and isinstance(raw_completed, (int, float))
                and not isinstance(raw_completed, bool)
                else None
            )
            actions.append(
                {
                    "id": aid,
                    "note_id": _clean_single_line(item.get("note_id"), max_chars=48),
                    "title": title,
                    "owner": _clean_single_line(item.get("owner"), max_chars=MAX_OWNER_CHARS),
                    "priority": _normalize_priority(item.get("priority")),
                    "due": _clean_single_line(item.get("due"), max_chars=MAX_DUE_CHARS),
                    "done": done,
                    "created_at_ms": int(item.get("created_at_ms") or 0),
                    "completed_at_ms": completed_ms,
                }
            )
            if len(actions) >= MAX_ACTIONS:
                break

        self._notes = notes
        self._actions = actions
        self._sort_notes()

        raw_active = raw.get("active_note_id")
        active_id = str(raw_active).strip() if isinstance(raw_active, str) else ""
        if active_id and active_id in seen_notes:
            self._active_note_id = active_id
        else:
            self._active_note_id = self._notes[0]["id"] if self._notes else None

    def _sort_notes(self) -> None:
        self._notes.sort(
            key=lambda n: (
                0 if n["pinned"] else 1,
                -int(n["updated_at_ms"]),
                -int(n["created_at_ms"]),
                n["id"],
            )
        )

    def _save(self) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "schema_version": STORAGE_SCHEMA_VERSION,
            "active_note_id": self._active_note_id,
            "notes": self._notes,
            "actions": self._actions,
            "updated_at_ms": now_ms(),
        }
        serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self._path.parent),
                prefix=".notes_desk.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(serialized)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self._path)
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def _find_note(self, note_id: str | None) -> dict[str, Any] | None:
        target = (
            note_id.strip()
            if isinstance(note_id, str) and note_id.strip()
            else self._active_note_id
        )
        if not target:
            return None
        return next((n for n in self._notes if n["id"] == target), None)

    def _find_action(self, item_id: str) -> dict[str, Any] | None:
        clean_id = item_id.strip()
        if not clean_id:
            return None
        return next((a for a in self._actions if a["id"] == clean_id), None)

    def set_notice(self, message: str) -> None:
        self._notice = _clean_single_line(message, max_chars=MAX_NOTICE_CHARS)

    def open_action_count(self) -> int:
        return sum(1 for item in self._actions if not item["done"])

    def badge(self) -> str:
        count = self.open_action_count()
        return str(count) if count > 0 else ""

    def create_note(
        self, *, title: str | None = None, template: str | None = None
    ) -> dict[str, Any]:
        chosen_template = (
            template.strip()
            if isinstance(template, str) and template.strip() in ALLOWED_TEMPLATES
            else self._default_template
        )
        default_title, default_tags, default_body = _template_spec(chosen_template, self._locale)
        clean_title = (
            _clean_single_line(title, max_chars=MAX_TITLE_CHARS) if title is not None else ""
        )
        ts = now_ms()
        note = {
            "id": f"note_{uuid.uuid4().hex[:12]}",
            "title": clean_title or default_title,
            "body": default_body,
            "tags": list(default_tags),
            "pinned": False,
            "created_at_ms": ts,
            "updated_at_ms": ts,
        }
        self._notes.insert(0, note)
        if len(self._notes) > MAX_NOTES:
            removed = self._notes[MAX_NOTES:]
            removed_ids = {n["id"] for n in removed}
            self._notes = self._notes[:MAX_NOTES]
            self._actions = [a for a in self._actions if a["note_id"] not in removed_ids]
        self._active_note_id = note["id"]
        self._last_export = None
        self._notice = ""
        self._sort_notes()
        self._save()
        return dict(note)

    def select_note(self, note_id: str) -> bool:
        target = next((n for n in self._notes if n["id"] == note_id.strip()), None)
        if target is None:
            self.set_notice("未找到目标笔记。" if is_zh_locale(self._locale) else "Note not found.")
            return False
        self._active_note_id = target["id"]
        self._notice = ""
        self._save()
        return True

    def save_note(
        self,
        *,
        note_id: str | None = None,
        title: str | None = None,
        body: str | None = None,
        tags: list[str] | str | None = None,
        pinned: bool | None = None,
    ) -> dict[str, Any] | None:
        note = self._find_note(note_id)
        if note is None:
            self.set_notice("未找到目标笔记。" if is_zh_locale(self._locale) else "Note not found.")
            return None
        if title is not None:
            clean_title = _clean_single_line(title, max_chars=MAX_TITLE_CHARS)
            note["title"] = clean_title or (
                "未命名笔记" if is_zh_locale(self._locale) else "Untitled Note"
            )
        if body is not None:
            note["body"] = _clean_multiline(body, max_chars=MAX_BODY_CHARS)
        if tags is not None:
            note["tags"] = _normalize_tags(tags)
        if isinstance(pinned, bool):
            note["pinned"] = pinned
        note["updated_at_ms"] = now_ms()
        self._active_note_id = note["id"]
        self._notice = ""
        self._sort_notes()
        self._save()
        return dict(note)

    def delete_note(self, note_id: str) -> bool:
        clean_id = note_id.strip()
        idx = next((i for i, n in enumerate(self._notes) if n["id"] == clean_id), None)
        if idx is None:
            self.set_notice("未找到目标笔记。" if is_zh_locale(self._locale) else "Note not found.")
            return False
        self._notes.pop(idx)
        # Drop actions bound to the deleted note so open-action badge counts never drift.
        self._actions = [a for a in self._actions if a["note_id"] != clean_id]
        if self._active_note_id == clean_id:
            self._active_note_id = self._notes[0]["id"] if self._notes else None
        if self._last_export and self._last_export.get("note_id") == clean_id:
            self._last_export = None
        self._notice = ""
        self._save()
        return True

    def append_note_content(
        self,
        *,
        content: str,
        heading: str | None = None,
        note_id: str | None = None,
        require_existing_id: bool = False,
    ) -> dict[str, Any] | None:
        clean_content = _clean_multiline(content, max_chars=MAX_BODY_CHARS).strip()
        if not clean_content:
            return None

        explicit_id = note_id.strip() if isinstance(note_id, str) and note_id.strip() else None
        if explicit_id is not None:
            note = next((n for n in self._notes if n["id"] == explicit_id), None)
            if note is None and require_existing_id:
                return None
        else:
            note = self._find_note(None)

        if note is None:
            created = self.create_note()
            note = next(n for n in self._notes if n["id"] == created["id"])

        existing_body = str(note["body"] or "")
        if heading and heading.strip():
            updated_body = _append_under_heading(existing_body, clean_content, heading)
        elif existing_body.strip():
            updated_body = f"{existing_body.rstrip()}\n\n{clean_content}"
        else:
            updated_body = clean_content

        note["body"] = updated_body[:MAX_BODY_CHARS]
        note["updated_at_ms"] = now_ms()
        self._active_note_id = note["id"]
        self._sort_notes()
        self._save()
        return dict(note)

    def append_excerpt(
        self, *, text: str, role: str | None = None, note_id: str | None = None
    ) -> dict[str, Any] | None:
        clean_text = _clean_multiline(text, max_chars=2_000).strip()
        if not clean_text:
            self.set_notice(
                "摘录内容不能为空。" if is_zh_locale(self._locale) else "Excerpt text is empty."
            )
            return None
        zh = is_zh_locale(self._locale)
        raw_role = _clean_single_line(role, max_chars=32) if role else ""
        role_lower = raw_role.lower()
        if role_lower == "user":
            speaker = "用户" if zh else "User"
        elif role_lower == "assistant":
            speaker = "HerLive"
        elif role_lower == "host":
            speaker = "会话笔记" if zh else "Host note"
        else:
            speaker = raw_role

        quoted_lines = [f"> {line}" if line.strip() else ">" for line in clean_text.split("\n")]
        if speaker:
            quoted_lines[0] = f"> **{speaker}**: {quoted_lines[0][2:]}"
        formatted = "\n".join(quoted_lines)
        updated = self.append_note_content(content=formatted, note_id=note_id)
        if updated is not None:
            self.set_notice(
                f"已摘录到「{updated['title']}」。"
                if zh
                else f"Appended excerpt to '{updated['title']}'."
            )
        return updated

    def add_action(
        self,
        *,
        title: str,
        note_id: str | None = None,
        owner: str | None = None,
        priority: str | None = None,
        due: str | None = None,
        require_existing_note: bool = False,
    ) -> dict[str, Any] | None:
        clean_title = _clean_single_line(title, max_chars=MAX_ACTION_TITLE_CHARS)
        if not clean_title:
            self.set_notice(
                "待办标题不能为空。"
                if is_zh_locale(self._locale)
                else "Action item title is required."
            )
            return None

        explicit_id = note_id.strip() if isinstance(note_id, str) and note_id.strip() else None
        resolved_note_id = ""
        if explicit_id is not None:
            matched = next((n for n in self._notes if n["id"] == explicit_id), None)
            if matched is None:
                if require_existing_note:
                    return None
                resolved_note_id = self._active_note_id or ""
            else:
                resolved_note_id = matched["id"]
        else:
            resolved_note_id = self._active_note_id or ""

        clean_owner = (
            _clean_single_line(owner, max_chars=MAX_OWNER_CHARS) if owner is not None else ""
        )
        if not clean_owner:
            clean_owner = self._default_owner

        item = {
            "id": f"act_{uuid.uuid4().hex[:12]}",
            "note_id": resolved_note_id,
            "title": clean_title,
            "owner": clean_owner,
            "priority": _normalize_priority(priority),
            "due": _clean_single_line(due, max_chars=MAX_DUE_CHARS),
            "done": False,
            "created_at_ms": now_ms(),
            "completed_at_ms": None,
        }
        self._actions.append(item)
        if len(self._actions) > MAX_ACTIONS:
            self._actions = self._actions[-MAX_ACTIONS:]
        self._notice = ""
        self._save()
        return dict(item)

    def toggle_action(self, item_id: str, *, done: bool | None = None) -> dict[str, Any] | None:
        item = self._find_action(item_id)
        if item is None:
            self.set_notice(
                "未找到目标待办。" if is_zh_locale(self._locale) else "Action item not found."
            )
            return None
        new_done = done if isinstance(done, bool) else (not item["done"])
        item["done"] = new_done
        item["completed_at_ms"] = now_ms() if new_done else None
        self._notice = ""
        self._save()
        return dict(item)

    def update_action(
        self,
        item_id: str,
        *,
        title: str | None = None,
        owner: str | None = None,
        priority: str | None = None,
        due: str | None = None,
        done: bool | None = None,
    ) -> dict[str, Any] | None:
        item = self._find_action(item_id)
        if item is None:
            self.set_notice(
                "未找到目标待办。" if is_zh_locale(self._locale) else "Action item not found."
            )
            return None
        if title is not None:
            clean_title = _clean_single_line(title, max_chars=MAX_ACTION_TITLE_CHARS)
            if clean_title:
                item["title"] = clean_title
        if owner is not None:
            item["owner"] = _clean_single_line(owner, max_chars=MAX_OWNER_CHARS)
        if priority is not None:
            item["priority"] = _normalize_priority(priority)
        if due is not None:
            item["due"] = _clean_single_line(due, max_chars=MAX_DUE_CHARS)
        if isinstance(done, bool):
            item["done"] = done
            item["completed_at_ms"] = now_ms() if done else None
        self._notice = ""
        self._save()
        return dict(item)

    def delete_action(self, item_id: str) -> bool:
        clean_id = item_id.strip()
        idx = next((i for i, a in enumerate(self._actions) if a["id"] == clean_id), None)
        if idx is None:
            self.set_notice(
                "未找到目标待办。" if is_zh_locale(self._locale) else "Action item not found."
            )
            return False
        self._actions.pop(idx)
        self._notice = ""
        self._save()
        return True

    def clear_completed(self, *, note_id: str | None = None) -> int:
        target = note_id.strip() if isinstance(note_id, str) and note_id.strip() else None
        before = len(self._actions)
        if target is None:
            self._actions = [a for a in self._actions if not a["done"]]
        else:
            self._actions = [
                a for a in self._actions if not (a["done"] and a["note_id"] == target)
            ]
        removed = before - len(self._actions)
        self._notice = ""
        if removed:
            self._save()
        return removed

    def update_session_meta(self, meta: dict[str, Any]) -> None:
        raw_sid = meta.get("session_id")
        session_id = str(raw_sid).strip() if isinstance(raw_sid, str) and raw_sid.strip() else None
        surface = _clean_single_line(meta.get("active_surface"), max_chars=64) or "cua_driver"
        self._session_meta = {
            "live": bool(meta.get("live", False)),
            "session_id": session_id,
            "active_surface": surface,
        }

    def add_transcript_entry(
        self, *, role: str, text: str, ts_ms: int | None = None
    ) -> bool:
        clean_text = _clean_single_line(text, max_chars=MAX_FEED_TEXT_CHARS)
        if not clean_text:
            return False
        raw_role = _clean_single_line(role, max_chars=24).lower()
        clean_role = "assistant" if raw_role == "assistant" else "user"
        stamp = (
            int(ts_ms)
            if isinstance(ts_ms, (int, float)) and not isinstance(ts_ms, bool)
            else now_ms()
        )

        # Avoid duplicating turns when `onTranscriptUpdate` and `context:transcript` overlap.
        for existing in self._transcript_feed[-6:]:
            if (
                existing["role"] == clean_role
                and existing["text"] == clean_text
                and abs(existing["ts_ms"] - stamp) <= 5_000
            ):
                existing["ts_ms"] = stamp
                return False

        self._transcript_feed.append({"role": clean_role, "text": clean_text, "ts_ms": stamp})
        if len(self._transcript_feed) > MAX_TRANSCRIPT_FEED:
            self._transcript_feed = self._transcript_feed[-MAX_TRANSCRIPT_FEED:]
        return True

    def merge_transcript_items(self, items: list[dict[str, Any]]) -> int:
        if not items:
            return 0
        normalized: list[dict[str, Any]] = []
        for raw in items:
            if not isinstance(raw, dict):
                continue
            text = _clean_single_line(raw.get("text"), max_chars=MAX_FEED_TEXT_CHARS)
            if not text:
                continue
            raw_role = _clean_single_line(raw.get("role"), max_chars=24).lower()
            role = "assistant" if raw_role == "assistant" else "user"
            raw_ts = raw.get("ts_ms")
            stamp = (
                int(raw_ts)
                if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool)
                else now_ms()
            )
            normalized.append({"role": role, "text": text, "ts_ms": stamp})

        if not normalized:
            return 0

        for entry in normalized:
            self.add_transcript_entry(
                role=entry["role"], text=entry["text"], ts_ms=entry["ts_ms"]
            )
        return len(normalized)

    def merge_host_notes(self, notes: list[dict[str, Any]]) -> int:
        if not notes:
            return 0
        existing_keys = {(item["text"], item["ts_ms"]) for item in self._host_notes}
        count = 0
        for raw in notes:
            if not isinstance(raw, dict):
                continue
            text = _clean_single_line(raw.get("text"), max_chars=MAX_FEED_TEXT_CHARS)
            if not text:
                continue
            raw_ts = raw.get("ts_ms")
            stamp = (
                int(raw_ts)
                if isinstance(raw_ts, (int, float)) and not isinstance(raw_ts, bool)
                else now_ms()
            )
            key = (text, stamp)
            if key not in existing_keys:
                existing_keys.add(key)
                self._host_notes.append({"text": text, "ts_ms": stamp})
            count += 1
        if len(self._host_notes) > MAX_HOST_NOTES:
            self._host_notes = self._host_notes[-MAX_HOST_NOTES:]
        return count

    def export_markdown(self, *, note_id: str | None = None) -> dict[str, str] | None:
        zh = is_zh_locale(self._locale)
        note = self._find_note(note_id)
        if note is None:
            self._last_export = None
            self.set_notice("没有可导出的笔记。" if zh else "No note available to export.")
            return None

        note_actions = [a for a in self._actions if a["note_id"] == note["id"]]
        tags_inline = ", ".join(_yaml_quote(tag) for tag in note["tags"])
        frontmatter_lines = [
            "---",
            f"title: {_yaml_quote(note['title'])}",
            f"id: {_yaml_quote(note['id'])}",
            f"tags: [{tags_inline}]",
            f"pinned: {'true' if note['pinned'] else 'false'}",
            f"created_at: {_yaml_quote(_format_iso_utc(note['created_at_ms']))}",
            f"updated_at: {_yaml_quote(_format_iso_utc(note['updated_at_ms']))}",
            "---",
        ]

        sections: list[str] = ["\n".join(frontmatter_lines)]
        body = str(note["body"] or "").strip()
        if not body.startswith(f"# {note['title']}"):
            sections.append(f"# {note['title']}")
        if body:
            sections.append(body)

        action_heading = "## 待办事项" if zh else "## Action Items"
        if note_actions:
            checklist = "\n".join(_format_action_line(a) for a in note_actions)
            sections.append(f"{action_heading}\n\n{checklist}")
        else:
            empty_label = "_暂无待办事项。_" if zh else "_No action items._"
            sections.append(f"{action_heading}\n\n{empty_label}")

        markdown = "\n\n".join(sections).strip() + "\n"
        filename = _safe_markdown_filename(note["title"], note["id"])
        export_obj = {
            "note_id": note["id"],
            "filename": filename,
            "markdown": markdown,
        }
        self._last_export = export_obj
        self.set_notice(
            f"已生成 Markdown：{filename}" if zh else f"Exported Markdown: {filename}"
        )
        return dict(export_obj)

    def build_call_brief(self, *, note_id: str | None = None, mode: str = "summary") -> str | None:
        clean_mode = mode if mode in ("summary", "open_actions") else "summary"
        note = self._find_note(note_id)
        if note is None:
            return None

        note_open = [a for a in self._actions if a["note_id"] == note["id"] and not a["done"]]
        if clean_mode == "open_actions":
            if not note_open and not note_id:
                note_open = [a for a in self._actions if not a["done"]]
            if not note_open:
                content = f"[Open Action Items] {note['title']}: No open action items remaining."
                return content[:MAX_EXTERNAL_EVENT_CHARS]
            lines = [f"[Open Action Items] {note['title']} ({len(note_open)} open)"]
            for idx, item in enumerate(note_open[:15], start=1):
                meta: list[str] = []
                if item["owner"]:
                    meta.append(f"@{item['owner']}")
                meta.append(item["priority"])
                if item["due"]:
                    meta.append(f"due {item['due']}")
                lines.append(f"{idx}. {item['title']} ({', '.join(meta)})")
            return "\n".join(lines)[:MAX_EXTERNAL_EVENT_CHARS]

        body_compact = " ".join(str(note["body"] or "").split())
        if len(body_compact) > 900:
            body_compact = body_compact[:897].rstrip() + "..."
        lines = [f"[Session Notes Summary] {note['title']}"]
        if body_compact:
            lines.append(body_compact)
        if note_open:
            lines.append(f"Open actions ({len(note_open)}):")
            for item in note_open[:8]:
                owner_tag = f" (@{item['owner']})" if item["owner"] else ""
                lines.append(f"- {item['title']}{owner_tag} [{item['priority']}]")
        else:
            lines.append("Open actions: 0")
        return "\n".join(lines)[:MAX_EXTERNAL_EVENT_CHARS]

    def snapshot_data(self) -> dict[str, Any]:
        raw_data = {
            "active_note_id": self._active_note_id,
            "session_meta": dict(self._session_meta),
            "notes": [dict(n, tags=list(n["tags"])) for n in self._notes],
            "actions": [dict(a) for a in self._actions],
            "transcript_feed": [dict(t) for t in self._transcript_feed],
            "host_notes": [dict(h) for h in self._host_notes],
            "last_export": dict(self._last_export) if self._last_export is not None else None,
            "notice": self._notice,
        }
        return _fit_panel_data(raw_data)
