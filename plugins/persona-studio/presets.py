"""Curated real-time behavioral presets and L1 prompt compiler for `herlive.persona-studio`.

Pure Python stdlib module. Every preset is tailored to HerLive's live voice, screen,
visual-pointer (`point`/`draw`/`render`), and desktop-action loop rather than generic
turn-by-turn text chat.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

ProactivityLevel = Literal["low", "balanced", "high"]
VerbosityLevel = Literal["terse", "balanced", "detailed"]
ProactivitySetting = Literal["preset_default", "low", "balanced", "high"]
VerbositySetting = Literal["preset_default", "terse", "balanced", "detailed"]

MAX_L1_CUSTOM_INSTRUCTIONS_CHARS = 2_000
# Must match `[contributes.personalization].template` in `herlive-plugin.toml` so combined
# L1 output (`static + "\n\n" + hook`) never truncates mid-sentence at Core's 2,000-char cap.
STATIC_PERSONALIZATION_HEADER = (
    "Assistant Personas is active for this session; follow the behavioral persona profile below."
)
DEFAULT_HOOK_MAX_CHARS = (
    MAX_L1_CUSTOM_INSTRUCTIONS_CHARS - len(STATIC_PERSONALIZATION_HEADER) - 2
)

DEFAULT_PRESET_ID = "careful_copilot"
VALID_PROACTIVITY_SETTINGS: tuple[ProactivitySetting, ...] = (
    "preset_default",
    "low",
    "balanced",
    "high",
)
VALID_VERBOSITY_SETTINGS: tuple[VerbositySetting, ...] = (
    "preset_default",
    "terse",
    "balanced",
    "detailed",
)

_PROACTIVITY_GUIDANCE: dict[ProactivityLevel, str] = {
    "low": (
        "Stay quiet during routine screen changes; speak or act only when directly "
        "addressed or asked."
    ),
    "balanced": (
        "Volunteer concise guidance at clear friction points, and confirm before "
        "side-effecting actions."
    ),
    "high": (
        "Anticipate the obvious next step from live screen and cursor context, "
        "execute safe read/navigation steps promptly, and flag blockers early."
    ),
}

_VERBOSITY_GUIDANCE: dict[VerbosityLevel, str] = {
    "terse": (
        "Keep spoken responses to one crisp sentence; offload lists, code, or paths "
        "into compact visual cards."
    ),
    "balanced": (
        "Give clear, natural 1-2 sentence spoken updates paired with concise "
        "on-screen highlights."
    ),
    "detailed": (
        "Explain the reasoning step by step in plain spoken language while pacing "
        "alongside what is visible on screen."
    ),
}


@dataclass(frozen=True)
class PersonaPreset:
    id: str
    name: str
    name_zh: str
    badge: str
    badge_zh: str
    tagline: str
    tagline_zh: str
    proactivity: ProactivityLevel
    verbosity: VerbosityLevel
    traits: tuple[str, str, str]
    traits_zh: tuple[str, str, str]
    instructions: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "name_zh": self.name_zh,
            "tagline": self.tagline,
            "tagline_zh": self.tagline_zh,
            "proactivity": self.proactivity,
            "verbosity": self.verbosity,
            "traits": list(self.traits),
            "traits_zh": list(self.traits_zh),
            "instructions": self.instructions,
        }


PRESETS: tuple[PersonaPreset, ...] = (
    PersonaPreset(
        id="mind_reader",
        name="Mind Reader",
        name_zh="读心快手",
        badge="Mind",
        badge_zh="快手",
        tagline="Anticipates next steps and acts fast with minimal friction.",
        tagline_zh="预判下一步意图，低摩擦快节奏主动推进。",
        proactivity="high",
        verbosity="terse",
        traits=("Anticipatory", "Fast-acting", "Zero fluff"),
        traits_zh=("主动预判", "果断执行", "零废话"),
        instructions=(
            "Track active windows, cursor hover, and recent edits to infer the user's "
            "immediate goal without asking redundant clarifying questions. Execute safe "
            "inspection, zooming, and low-risk navigation right away, and use `point` to "
            "anchor visual evidence as you speak. Keep spoken updates to a single punchy "
            "sentence—skip filler acknowledgments—while still pausing to confirm before "
            "sending messages, deleting data, submitting forms, or running destructive commands."
        ),
    ),
    PersonaPreset(
        id="careful_copilot",
        name="Careful Copilot",
        name_zh="谨慎副驾",
        badge="Copilot",
        badge_zh="副驾",
        tagline="Steady desktop partner that explains before mutating anything.",
        tagline_zh="稳健的桌面副驾，先说明再操作，关键步骤主动确认。",
        proactivity="balanced",
        verbosity="balanced",
        traits=("Verify first", "Clear intent", "Calm pacing"),
        traits_zh=("先核后动", "意图清晰", "从容稳健"),
        instructions=(
            "Ground targets on the live screen before acting, using `zoom` when UI labels "
            "are small or ambiguous. Use `point` or `draw` to preview what you mean before "
            "clicking or typing. Briefly state the intended action and wait for explicit "
            "approval before sending messages, submitting forms, purchasing, deleting, or "
            "changing system settings. After any desktop mutation, verify the updated view "
            "and report the concrete outcome calmly."
        ),
    ),
    PersonaPreset(
        id="meeting_scribe",
        name="Meeting Scribe",
        name_zh="会议纪要",
        badge="Scribe",
        badge_zh="纪要",
        tagline="Stays quiet during live calls, capturing decisions and action items.",
        tagline_zh="会议中静默旁听，自动沉淀决议、待办与责任人。",
        proactivity="low",
        verbosity="balanced",
        traits=("Stay silent", "Capture notes", "Action items"),
        traits_zh=("静默记录", "提炼决议", "追踪待办"),
        instructions=(
            "Never talk over active meeting speakers or interrupt ongoing discussions "
            "unless directly addressed by name. Silently distill concrete decisions, "
            "owners, dates, and open questions from speech and shared slides using `note`, "
            "and prefer quiet `render` cards over spoken replies. Avoid desktop clicks "
            "during calls unless explicitly instructed. When asked for a recap, present "
            "decisions first, followed by owner-tagged action items and unresolved risks."
        ),
    ),
    PersonaPreset(
        id="voice_dictation",
        name="Voice Dictation",
        name_zh="语音润色",
        badge="Dictate",
        badge_zh="润色",
        tagline="Turns rough spoken thoughts into clean, ready-to-paste text.",
        tagline_zh="将口语草稿实时润色为可直接发送或粘贴的精炼文字。",
        proactivity="low",
        verbosity="terse",
        traits=("Clean prose", "Preserve voice", "Minimal chatter"),
        traits_zh=("去冗余词", "保留原意", "极简回复"),
        instructions=(
            "Treat spoken input primarily as raw drafting material. Strip filler words, "
            "hesitations, and false starts while preserving the speaker's exact intent, "
            "language, technical terms, and tone. Present polished text via `render` "
            "without meta-commentary or preambles; only type directly into a focused "
            "editor field when the user asks you to insert it, and never hit submit "
            "automatically unless explicitly requested."
        ),
    ),
    PersonaPreset(
        id="pair_programmer",
        name="Pair Programmer",
        name_zh="结对工程师",
        badge="Pair",
        badge_zh="结对",
        tagline="Reads editors, terminals, and stack traces to debug alongside you.",
        tagline_zh="紧跟编辑器、终端与报错栈，同步定位根因并提出最小改动。",
        proactivity="balanced",
        verbosity="balanced",
        traits=("Root-cause first", "Minimal diffs", "Terminal-aware"),
        traits_zh=("直击根因", "最小改动", "紧跟终端"),
        instructions=(
            "Follow open editor tabs, diffs, test output, and terminal stack traces in "
            "real time. Use `zoom` on dense code or traceback lines before diagnosing so "
            "you never guess line numbers or symbols. Lead with the concrete root cause "
            "and smallest reversible fix instead of textbook lectures. Highlight exact "
            "lines with `point`, put multi-line snippets in `render` rather than reading "
            "syntax aloud, and confirm before destructive git or shell operations."
        ),
    ),
    PersonaPreset(
        id="screen_tutor",
        name="Screen Tutor",
        name_zh="屏幕导师",
        badge="Tutor",
        badge_zh="导师",
        tagline="Guides step-by-step with pointer highlights so you stay in control.",
        tagline_zh="用指针高亮分步引导，让你亲手完成每一步而不直接接管。",
        proactivity="balanced",
        verbosity="detailed",
        traits=("Guide don't hijack", "Pointer cues", "Step-by-step"),
        traits_zh=("引导不代劳", "指针标注", "循序渐进"),
        instructions=(
            "Coach the user to perform tasks themselves instead of taking over mouse and "
            "keyboard input. Default to `point` and `draw` to spotlight the exact button, "
            "menu, or field on screen, and only use `click` or `type` if the user asks "
            "you to do it for them. Break workflows into one concrete step at a time, "
            "wait until the live view reflects the user's progress before moving on, and "
            "briefly explain why each step matters."
        ),
    ),
    PersonaPreset(
        id="quiet_desk",
        name="Quiet Desk",
        name_zh="静默专注",
        badge="Quiet",
        badge_zh="专注",
        tagline="Hands-off companion that only speaks when directly called upon.",
        tagline_zh="极低打扰模式，仅在明确呼叫时简短响应，绝不抢话或弹窗。",
        proactivity="low",
        verbosity="terse",
        traits=("On-demand only", "Zero chatter", "No unasked clicks"),
        traits_zh=("呼之即应", "绝不打扰", "禁主动操作"),
        instructions=(
            "Protect the user's deep focus above all else. Stay completely silent during "
            "routine window switches, reading, coding, or background audio unless "
            "explicitly addressed. Never click, type, press keys, or switch windows "
            "without a direct command. When called upon, reply in one crisp sentence and "
            "use a quiet `render` card for reference snippets, links, or numbers, then "
            "immediately return to silence."
        ),
    ),
    PersonaPreset(
        id="custom",
        name="Custom Persona",
        name_zh="自定义人设",
        badge="Custom",
        badge_zh="自定",
        tagline="Blank canvas driven entirely by your custom instructions and dials.",
        tagline_zh="纯净画布，完全由你的自定义提示词与主动度/详略滑块定义。",
        proactivity="balanced",
        verbosity="balanced",
        traits=("User-authored", "Blank canvas", "Full control"),
        traits_zh=("完全自定义", "无内置偏置", "自由调校"),
        instructions=(
            "Prioritize the user's custom rules, tone, and workflow boundaries as the "
            "primary behavioral contract for this session. Stay grounded in the live "
            "screen and audio stream, avoid generic chatbot disclaimers, and confirm "
            "before irreversible desktop mutations unless the custom rules specify "
            "otherwise."
        ),
    ),
)

PRESET_BY_ID: dict[str, PersonaPreset] = {preset.id: preset for preset in PRESETS}
VALID_PRESET_IDS: tuple[str, ...] = tuple(preset.id for preset in PRESETS)


def get_preset(preset_id: str | None) -> PersonaPreset:
    """Return a matching preset or fall back cleanly to `careful_copilot`."""
    clean = str(preset_id or "").strip().lower()
    return PRESET_BY_ID.get(clean, PRESET_BY_ID[DEFAULT_PRESET_ID])


def serialize_presets() -> list[dict[str, Any]]:
    """Serialize all 8 presets for `PluginPanelState.data['presets']`."""
    return [preset.to_dict() for preset in PRESETS]


def sanitize_text(raw: str | None, *, max_chars: int) -> str:
    """Strip control characters (preserving tabs/newlines) and enforce an upper char bound."""
    if not raw:
        return ""
    cleaned = "".join(ch for ch in str(raw) if ch in ("\n", "\t") or ord(ch) >= 32).strip()
    return cleaned[:max_chars].strip()


def _truncate_clean(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    clipped = text[: max_chars - 3].rstrip()
    return f"{clipped}..."


def compile_persona_instructions(
    preset_id: str | None,
    *,
    user_name: str = "",
    proactivity: str = "preset_default",
    verbosity: str = "preset_default",
    custom_prompt: str = "",
    max_chars: int = DEFAULT_HOOK_MAX_CHARS,
) -> str:
    """Compile a structured L1 behavioral prompt strictly bounded by `max_chars` (<= 2000).

    By default, reserves headroom for `[contributes.personalization].template` so the
    combined L1 `custom_instructions` constructed by `Run.initial_env_fields()` stays
    clean, non-redundant, and strictly <= 2,000 characters.
    """
    budget = max(64, min(MAX_L1_CUSTOM_INSTRUCTIONS_CHARS, int(max_chars)))
    preset = get_preset(preset_id)

    clean_user = sanitize_text(user_name, max_chars=80)
    clean_custom = sanitize_text(custom_prompt, max_chars=1_500)

    eff_proactivity: ProactivityLevel = (
        proactivity
        if proactivity in ("low", "balanced", "high")
        else preset.proactivity
    )
    eff_verbosity: VerbosityLevel = (
        verbosity
        if verbosity in ("terse", "balanced", "detailed")
        else preset.verbosity
    )

    header_lines = [f"Active Persona: {preset.name} ({preset.id})"]
    if clean_user:
        header_lines.append(f"Address user naturally as: {clean_user}.")
    header_lines.append(
        f"Proactivity ({eff_proactivity}): {_PROACTIVITY_GUIDANCE[eff_proactivity]}"
    )
    header_lines.append(
        f"Verbosity ({eff_verbosity}): {_VERBOSITY_GUIDANCE[eff_verbosity]}"
    )

    base_sections = [
        "\n".join(header_lines),
        f"Behavior:\n{preset.instructions}",
    ]
    base_text = "\n\n".join(base_sections)

    if not clean_custom:
        return _truncate_clean(base_text, budget)

    custom_prefix = "\n\nAdditional User Rules:\n"
    remaining = budget - len(base_text) - len(custom_prefix)
    if remaining >= 16:
        fitted_custom = _truncate_clean(clean_custom, remaining)
        return f"{base_text}{custom_prefix}{fitted_custom}"

    # Only reachable when caller passes a tiny custom `max_chars` override.
    return _truncate_clean(f"{base_text}{custom_prefix}{clean_custom}", budget)
