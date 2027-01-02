"""Regression tests for `herlive.fluxmem-memory` adaptive structures, BMM gate, and RPC worker."""

from __future__ import annotations

import importlib
import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

PLUGIN_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_DIR.parents[1]

if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from fluxmem_engine import (  # noqa: E402
    FluxMemEngine,
    FluxMemSettings,
    _validate_outbound_base_url,
    bmm_gate_posteriors,
    extract_app_name,
    extract_keywords_and_entities,
    select_adaptive_structure,
)


def test_bmm_probabilistic_gate_separates_signal_from_distractors() -> None:
    scores = [0.89, 0.84, 0.19, 0.16, 0.14, 0.11]
    posteriors, accepted = bmm_gate_posteriors(scores, tau_bmm=0.65, m_min=1)
    assert accepted == [0, 1]
    assert posteriors[0] >= 0.75
    assert posteriors[1] >= 0.70
    assert all(p < 0.35 for p in posteriors[2:])

    noise_posts, noise_acc = bmm_gate_posteriors([0.04, 0.06, 0.03], tau_bmm=0.65, m_min=1)
    assert noise_acc == []
    assert noise_posts == [0.0, 0.0, 0.0]


def test_adaptive_structure_selector_linear_graph_and_hierarchy() -> None:
    # 1. Sequential operational workflow -> Linear
    linear_pages: list[dict[str, Any]] = []
    for u_txt, a_txt in [
        ("第一步先编译 rust core 二进制", "编译通过"),
        ("第二步跑 pytest 测试套件", "测试全部通过"),
        ("最后打包 dmg 安装包并重启", "已完成打包"),
    ]:
        kw, ents = extract_keywords_and_entities(f"{u_txt} {a_txt}", "Terminal")
        linear_pages.append(
            {
                "page_id": f"p{len(linear_pages)}",
                "user_input": u_txt,
                "agent_response": a_txt,
                "keywords": kw,
                "entities": ents,
            }
        )
    assert select_adaptive_structure(linear_pages).structure_type == "linear"

    # 2. Dense multi-entity relational discussion -> Graph
    graph_pages: list[dict[str, Any]] = []
    for u_txt, a_txt in [
        ("HerLive-Gateway 连接 vLLM 和本地 GPU 节点上的 Qwen 模型", "网关通过 loopback 对接 vLLM"),
        ("HerLive-Plugins 依赖 verify_plugin 关联 GitHub Pages 注册表", "已建立实体关联"),
    ]:
        kw, ents = extract_keywords_and_entities(f"{u_txt} {a_txt}", "Chrome")
        graph_pages.append(
            {
                "page_id": f"g{len(graph_pages)}",
                "user_input": u_txt,
                "agent_response": a_txt,
                "keywords": kw,
                "entities": ents,
            }
        )
    assert select_adaptive_structure(graph_pages).structure_type == "graph"

    # 3. Broad multi-topic branching turns -> Hierarchy
    hier_pages: list[dict[str, Any]] = []
    for u_txt, a_txt in [
        ("一方面先看音频降噪采样率方案一", "音频采样采用 16kHz"),
        ("另一方面看看海报排版字号色彩配比", "遵循 60-30-10 配色法则"),
        ("再换个模块梳理数据库备份归档压缩策略", "采用 30 天滚动归档"),
        ("最后总结一下明天的演示口播提纲框架", "控制在两分钟以内"),
    ]:
        kw, _ = extract_keywords_and_entities(f"{u_txt} {a_txt}")
        hier_pages.append(
            {
                "page_id": f"h{len(hier_pages)}",
                "user_input": u_txt,
                "agent_response": a_txt,
                "keywords": kw,
                "entities": [],
            }
        )
    assert select_adaptive_structure(hier_pages).structure_type == "hierarchy"


def test_slot_revision_privacy_filter_and_hybrid_recall(tmp_path: Path) -> None:
    settings = FluxMemSettings(stim_capacity=3, heat_promotion_threshold=3.2)
    engine = FluxMemEngine(tmp_path / "fluxmem.db", settings)
    try:
        # Privacy guard skips 1Password and banking windows
        priv_res = engine.record_turn(
            session_id="s1",
            user_input="我的主密码是 secret123",
            agent_response="已忽略",
            foreground_app="1Password 8 - Vault",
        )
        assert priv_res["stored"] is False
        assert priv_res["reason"] == "private_window"

        # Slot conflict revision replaces stale value cleanly
        r1 = engine.remember(
            content="旧开发目录在 legacy-workspace 路径",
            category="fact",
            slot="active_repo",
            app_scope="Terminal",
            pinned=True,
        )
        assert r1["action"] == "created"

        r2 = engine.remember(
            content="主仓库位于 HerLive/HerLive，统一通过特性分支提交 PR",
            category="fact",
            slot="active_repo",
            app_scope="Terminal",
            pinned=True,
        )
        assert r2["action"] == "revised_slot"
        assert r2["entry_id"] == r1["entry_id"]

        digest = engine.build_l1_session_digest()
        assert "HerLive/HerLive" in digest
        assert "legacy-workspace" not in digest

        # Ingest 3 graph-rich turns to trigger automatic STIM -> MTEM flush & heat promotion
        engine.record_turn(
            session_id="s1",
            user_input="本地推理网关连接 SGLang 和 Triton 节点上的语音多模态服务",
            agent_response="已对接 8443 端口",
            foreground_app="Terminal - ssh",
        )
        engine.record_turn(
            session_id="s1",
            user_input="SGLang 开启了前缀缓存和长上下文滑窗保护",
            agent_response="缓存策略已切换为前缀冻结模式",
            foreground_app="Terminal - ssh",
        )
        flush_turn = engine.record_turn(
            session_id="s1",
            user_input="部署文档与 SGLang 配置文件已同步更新",
            agent_response="已生成部署指南",
            foreground_app="Terminal - ssh",
        )
        assert flush_turn["flushed_episode_id"] is not None

        hits = engine.recall(
            "SGLang 前缀缓存与 8443 端口", app_scope="Terminal - zsh", limit=4, allow_remote=False
        )
        assert len(hits) >= 1
        assert any("SGLang" in h.content or "8443" in h.content for h in hits)
        assert all(h.posterior > 0.0 for h in hits)

        del_res = engine.forget("active_repo")
        assert del_res["deleted"] == 1
    finally:
        engine.close()


def test_security_ssrf_like_wildcards_snapshot_cap_and_mixed_dims(tmp_path: Path) -> None:
    # 1. Outbound URL validator rejects file://, cleartext remote http://, and credentials-in-URL.
    local_embed_file = tmp_path / "embeddings"
    local_embed_file.write_text(
        json.dumps({"data": [{"embedding": [1.0, 0.0]}]}), encoding="utf-8"
    )
    assert _validate_outbound_base_url(f"file://{tmp_path}") is None
    assert _validate_outbound_base_url("http://169.254.169.254/latest") is None
    assert _validate_outbound_base_url("http://api.example.com/v1") is None
    assert _validate_outbound_base_url("https://user:pass@api.example.com/v1") is None
    assert _validate_outbound_base_url("http://127.0.0.1:8080/v1") == "http://127.0.0.1:8080/v1"
    assert _validate_outbound_base_url("https://api.example.com/v1/") == "https://api.example.com/v1"

    file_engine = FluxMemEngine(
        tmp_path / "ssrf.db",
        FluxMemSettings(
            api_base_url=f"file://{tmp_path}",
            embedding_model="test-model",
            api_key="sk-secret-do-not-leak",
        ),
    )
    try:
        assert file_engine._try_remote_embedding("probe") is None  # noqa: SLF001
    finally:
        file_engine.close()

    # 2. SQL LIKE wildcards (`%`, `_`) and overly short queries must not wipe LTSM entries.
    engine = FluxMemEngine(tmp_path / "hardening.db", FluxMemSettings(stim_capacity=20))
    try:
        engine.remember(content="Keep coverage at 100% on contract checks", category="fact")
        engine.remember(content="Prefer dark theme inside VS Code", category="profile")
        engine.remember(content="Run pytest before opening any pull request", category="workflow")

        assert engine.forget("%")["deleted"] == 0
        assert engine.forget("_")["deleted"] == 0
        assert engine.forget("a")["deleted"] == 0
        assert engine.snapshot()["stats"]["ltsm_count"] == 3

        # Escaped literal '%' matches only the entry that actually contains '100%'.
        assert engine.forget("100%")["deleted"] == 1
        assert engine.snapshot()["stats"]["ltsm_count"] == 2

        # 3. Mixed-dimension stored vector (e.g. from another remote model) still recalls locally.
        row = engine.remember(content="Rust workspace builds via cargo nextest", category="fact")
        with sqlite3.connect(str(tmp_path / "hardening.db")) as conn:
            conn.execute(
                "UPDATE ltsm_entries SET embedding_json = ? WHERE entry_id = ?",
                (json.dumps([0.5, 0.5, 0.5, 0.5]), row["entry_id"]),
            )
        mixed_hits = engine.recall("cargo nextest rust workspace", limit=3, allow_remote=False)
        assert any(h.memory_id == row["entry_id"] for h in mixed_hits)

        # 4. Snapshot stays strictly under host's 256 KiB cap even with 10 distinct MTEM episodes.
        topics = (
            "astronomy",
            "botany",
            "ceramics",
            "geology",
            "linguistics",
            "meteorology",
            "origami",
            "sailing",
            "typography",
            "zoology",
        )
        for ep_idx, topic in enumerate(topics):
            for turn_idx in range(20):
                engine.record_turn(
                    session_id=f"sess_{ep_idx}",
                    user_input=(
                        f"{topic}_{ep_idx}_turn_{turn_idx} "
                        + " ".join(f"{topic}note{k}" for k in range(24))
                    ),
                    agent_response=(
                        f"{topic}_resp_{turn_idx} "
                        + " ".join(f"{topic}detail{k}" for k in range(24))
                    ),
                    foreground_app=f"{topic.title()}App - Window {turn_idx}",
                )
        snap = engine.snapshot()
        assert snap["stats"]["mtem_count"] >= 8
        assert all("pages" not in ep for ep in snap["mtem"])
        snap_bytes = len(json.dumps(snap, ensure_ascii=False).encode("utf-8"))
        assert snap_bytes < 200_000
    finally:
        engine.close()

    assert extract_app_name("Chrome - PR #2 Review") == "Chrome"
    assert extract_app_name("VS Code · worker.py") == "VS Code"


def test_worker_jsonrpc_lifecycle_tools_privacy_dedup_and_verify_plugin(tmp_path: Path) -> None:
    verifier = REPO_ROOT / "skills" / "herlive-plugin-dev" / "scripts" / "verify_plugin.py"
    if verifier.is_file():
        v_proc = subprocess.run(
            [sys.executable, str(verifier), str(PLUGIN_DIR), "--smoke-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert v_proc.returncode == 0, v_proc.stderr or v_proc.stdout

    tomllib = importlib.import_module("tomllib")
    raw_manifest = tomllib.loads((PLUGIN_DIR / "herlive-plugin.toml").read_text(encoding="utf-8"))
    assert raw_manifest["version"] == "1.0.2"
    # Least-privilege: unused context:* permissions and dead extraction_model must stay removed.
    assert not any(p.startswith("context:") for p in raw_manifest["permissions"])
    setting_keys = [f["key"] for f in raw_manifest["settings"]["fields"]]
    assert "extraction_model" not in setting_keys
    tools_by_name = {t["name"]: t for t in raw_manifest["contributes"]["external_tools"]}
    assert tools_by_name["memory_recall"]["is_read_only"] is True
    assert tools_by_name["memory_remember"]["is_read_only"] is False
    assert tools_by_name["memory_forget"]["is_read_only"] is False

    # Validate against HerLive canonical Pydantic PluginManifest if available
    sibling_server = REPO_ROOT.parent / "HerLive" / "server"
    if (sibling_server / "contracts" / "plugins.py").is_file():
        if str(sibling_server) not in sys.path:
            sys.path.insert(0, str(sibling_server))
        contracts_plugins = importlib.import_module("contracts.plugins")
        manifest = contracts_plugins.PluginManifest.model_validate(raw_manifest)
        assert manifest.id == "herlive.fluxmem-memory"
        assert len(manifest.contributes.external_tools) == 3

    # Full JSON-RPC worker roundtrip test
    proc = subprocess.Popen(
        [sys.executable, str(PLUGIN_DIR / "worker.py")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None and proc.stdout is not None

    notifications: list[dict[str, Any]] = []

    def rpc_call(req_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert proc.stdin is not None and proc.stdout is not None
        payload = json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        proc.stdin.write(payload + "\n")
        proc.stdin.flush()
        while True:
            line = proc.stdout.readline()
            assert line, "Worker exited unexpectedly"
            msg = json.loads(line)
            if "id" not in msg:
                notifications.append(msg)
                continue
            assert msg["id"] == req_id
            return msg["result"]

    try:
        init_res = rpc_call(
            1,
            "initialize",
            {
                "protocol_version": 1,
                "plugin_id": "herlive.fluxmem-memory",
                "locale": "zh-CN",
                "data_dir": str(tmp_path / "worker-data"),
                "settings": {"auto_recall_mode": "hybrid", "stim_capacity": 4},
                "permissions": [],
            },
        )
        assert init_res["ok"] is True

        # Fail-closed privacy: `foreground: None` in onTranscriptUpdate never writes to SQLite.
        rpc_call(
            2,
            "hook.invoke",
            {
                "hook": "onTranscriptUpdate",
                "payload": {
                    "role": "user",
                    "text": "My bank PIN is 987654",
                    "foreground": None,
                },
            },
        )
        rpc_call(
            3,
            "hook.invoke",
            {
                "hook": "onAssistantResponse",
                "payload": {"channel": "speak", "text": "Understood"},
            },
        )
        panel_after_priv = rpc_call(
            4,
            "ui.action",
            {"action_id": "fluxmem-stage", "event": "snapshot", "payload": {}},
        )
        assert panel_after_priv["data"]["stats"]["stim_count"] == 0

        # Non-private turn with dual speak + caption callbacks coalesces into 1 STIM row.
        rpc_call(
            5,
            "hook.invoke",
            {
                "hook": "onTranscriptUpdate",
                "payload": {
                    "role": "user",
                    "text": "帮我检查一下前端构建命令",
                    "foreground": "Chrome - PR #2",
                },
            },
        )
        rpc_call(
            6,
            "hook.invoke",
            {
                "hook": "onAssistantResponse",
                "payload": {"channel": "speak", "text": "好的，马上查看。"},
            },
        )
        rpc_call(
            7,
            "hook.invoke",
            {
                "hook": "onAssistantResponse",
                "payload": {"channel": "caption", "text": "好的，可以运行 npm run build 检查。"},
            },
        )
        panel_after_turn = rpc_call(
            8,
            "ui.action",
            {"action_id": "fluxmem-stage", "event": "snapshot", "payload": {}},
        )
        assert panel_after_turn["data"]["stats"]["stim_count"] == 1
        assert "npm run build" in panel_after_turn["data"]["stim"][0]["agent_response"]
        assert panel_after_turn["data"]["stim"][0]["user_input"] == "帮我检查一下前端构建命令"

        rem_res = rpc_call(
            9,
            "tool.execute",
            {
                "tool": "memory_remember",
                "action_id": "D1",
                "generation": 1,
                "args": {
                    "content": "在 VS Code 提交前端代码前必须跑多视口截图自检",
                    "category": "workflow",
                    "slot": "frontend_qa_gate",
                    "app_scope": "VS Code",
                    "pinned": False,
                },
            },
        )
        assert rem_res["status"] == "verified"

        # Same-app tab switch (`Chrome - PR #2` -> `Chrome - Docs`) does NOT fire app-switch recall.
        notifications.clear()
        rpc_call(
            10,
            "hook.invoke",
            {"hook": "onViewChanged", "payload": {"foreground": "Chrome - Docs"}},
        )
        assert [n for n in notifications if n.get("method") == "session.external_event"] == []

        # Switching to VS Code (`App - Window` delimiter) triggers passive next_turn recall.
        notifications.clear()
        rpc_call(
            11,
            "hook.invoke",
            {"hook": "onViewChanged", "payload": {"foreground": "VS Code - SessionWorkspace.tsx"}},
        )
        ext_events = [n for n in notifications if n.get("method") == "session.external_event"]
        assert len(ext_events) == 1
        assert ext_events[0]["params"]["wake_policy"] == "next_turn"
        assert "多视口截图自检" in ext_events[0]["params"]["content"]

        # Tool recall returns BMM posterior evidence; non-numeric limit yields invalid_argument.
        bad_limit = rpc_call(
            12,
            "tool.execute",
            {
                "tool": "memory_recall",
                "action_id": "D2",
                "generation": 2,
                "args": {"query": "VS Code", "limit": "not-an-int"},
            },
        )
        assert bad_limit["status"] == "error"
        assert bad_limit["error_code"] == "invalid_argument"

        rec_res = rpc_call(
            13,
            "tool.execute",
            {
                "tool": "memory_recall",
                "action_id": "D3",
                "generation": 3,
                "args": {"query": "VS Code 前端代码截图自检规范"},
            },
        )
        assert rec_res["status"] == "verified"
        assert "P=" in rec_res["evidence"]

        # Unrelated query sharing only 1 CJK character ("点"/"检") must be rejected by BMM gate.
        noise_res = rpc_call(
            14,
            "tool.execute",
            {
                "tool": "memory_recall",
                "action_id": "D3b",
                "generation": 3,
                "args": {"query": "今晚点哪家川菜麻辣火锅外卖"},
            },
        )
        assert noise_res["status"] == "verified"
        assert "No matching memories passed" in noise_res["evidence"]

        # Compaction hook returns pinned_facts
        comp_res = rpc_call(15, "hook.invoke", {"hook": "onBeforeCompact", "payload": {}})
        assert len(comp_res["pinned_facts"]) >= 1

        shut_res = rpc_call(16, "shutdown", {})
        assert shut_res["ok"] is True
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_cross_tier_staleness_retirement_multi_hop_and_session_reset(tmp_path: Path) -> None:
    settings = FluxMemSettings(stim_capacity=3, heat_promotion_threshold=4.5)
    engine = FluxMemEngine(tmp_path / "fluxmem_v102.db", settings)
    try:
        # 1. Early conversational turns mention legacy-herdive (including heuristic "记得...")
        engine.record_turn(
            session_id="s1",
            user_input="早期先在 legacy-herdive 分支改代码",
            agent_response="已记录 legacy-herdive",
            foreground_app="Terminal - zsh",
        )
        engine.record_turn(
            session_id="s1",
            user_input="记得平时默认个人开发分支都是 legacy-herdive",
            agent_response="好的",
            foreground_app="Terminal - zsh",
        )
        engine.flush_stim_to_mtem()

        # 2. Explicit slot revision updates personal_dev_branch from legacy-herdive -> mingfei
        engine.remember(
            content="个人开发分支早期规定使用 legacy-herdive 分支",
            category="workflow",
            slot="personal_dev_branch",
            app_scope="Terminal",
            pinned=True,
        )
        rev = engine.remember(
            content="个人开发分支规范已更新：现在一律切到 mingfei 分支修改并提 PR",
            category="workflow",
            slot="personal_dev_branch",
            app_scope="Terminal",
            pinned=True,
        )
        assert rev["action"] == "revised_slot"

        # Force high heat on the older MTEM episode and run maintenance: must NOT resurrect
        with engine._conn:
            engine._conn.execute("UPDATE mtem_episodes SET heat_score = 12.0")
        engine.run_maintenance_cycle()

        l1_digest = engine.build_l1_session_digest()
        assert "mingfei" in l1_digest
        assert "legacy-herdive" not in l1_digest

        branch_hits = engine.recall("平时默认个人开发分支名字", app_scope="Terminal", limit=4)
        assert any("mingfei" in h.content for h in branch_hits)
        assert all("legacy-herdive" not in h.content for h in branch_hits)

        # 3. 2-hop Graph episode with >80 char turn preserves tail tokens ("vis_qsa_snap")
        engine.record_turn(
            session_id="s2",
            user_input="发给外部熟人试用的独立安装包统一连 AutoDL-BJ-Node07 推理服务器",
            agent_response="试用安装包已关联 AutoDL-BJ-Node07",
            foreground_app="Chrome - Console",
        )
        engine.record_turn(
            session_id="s2",
            user_input=(
                "AutoDL-BJ-Node07 上的 HerLive-LLM-Gateway 绑定 18443 端口"
                "并同时开启了 live_prefix 与 vis_qsa_snap 两个关键策略"
            ),
            agent_response="已记录 18443 端口与两项策略",
            foreground_app="Chrome - Console",
        )
        engine.flush_stim_to_mtem()
        hop_hits = engine.recall("发给外部熟人试用的独立安装包 推理网关端口策略", limit=3)
        joined_hop = " ".join(h.content for h in hop_hits)
        assert "18443" in joined_hop
        assert "vis_qsa_snap" in joined_hop
    finally:
        engine.close()

    # 4. Worker resets _active_foreground and _active_is_private across session boundaries
    worker_spec = importlib.util.spec_from_file_location("fluxmem_worker", PLUGIN_DIR / "worker.py")
    assert worker_spec is not None and worker_spec.loader is not None
    worker_mod = importlib.util.module_from_spec(worker_spec)
    worker_spec.loader.exec_module(worker_mod)
    emitted: list[tuple[str, dict]] = []
    w = worker_mod.FluxMemWorker()
    w._emit_notification = lambda method, params: emitted.append((method, params))  # type: ignore[method-assign]
    w.handle_initialize(
        {
            "locale": "zh-CN",
            "data_dir": str(tmp_path / "w_reset"),
            "settings": {"auto_recall_mode": "hybrid"},
        }
    )
    try:
        w.handle_tool(
            {
                "tool": "memory_remember",
                "args": {
                    "content": (
                        "在 VS Code 终端跑前端单测必须加 PATH=/opt/homebrew/bin:$PATH npm test"
                    ),
                    "category": "workflow",
                    "slot": "vscode_test_env",
                    "app_scope": "VS Code",
                    "pinned": False,
                },
            }
        )
        # Session 1 ends while user is inside VS Code (and after seeing a private window)
        w.handle_hook({"hook": "onSessionStart", "payload": {"session_id": "sess_a"}})
        w.handle_hook({"hook": "onViewChanged", "payload": {"foreground": None}})
        w.handle_hook({"hook": "onViewChanged", "payload": {"foreground": "VS Code - App.tsx"}})
        w.handle_hook({"hook": "onSessionEnd", "payload": {"session_id": "sess_a"}})

        # Session 2 starts directly in VS Code -> must fire next_turn passive recall immediately!
        w.handle_hook({"hook": "onSessionStart", "payload": {"session_id": "sess_b"}})
        emitted.clear()
        w.handle_hook({"hook": "onViewChanged", "payload": {"foreground": "VS Code - index.ts"}})
        recall_events = [p for m, p in emitted if m == "session.external_event"]
        assert len(recall_events) == 1
        assert recall_events[0]["wake_policy"] == "next_turn"
        assert "/opt/homebrew/bin" in recall_events[0]["content"]
    finally:
        w.handle_shutdown()
