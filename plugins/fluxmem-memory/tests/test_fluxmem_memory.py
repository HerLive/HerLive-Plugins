"""Regression tests for `herlive.fluxmem-memory` adaptive structures, BMM gate, and RPC worker."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PLUGIN_DIR.parents[1]

if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from fluxmem_engine import (  # noqa: E402 - plugin local module path setup
    FluxMemEngine,
    FluxMemSettings,
    bmm_gate_posteriors,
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
    linear_pages = []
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
    graph_pages = []
    for u_txt, a_txt in [
        ("HerLive-LLM-Gateway 连接 SGLang 和 AutoDL 上的 Qwen4", "网关通过 loopback 对接 SGLang"),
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
    hier_pages = []
    for u_txt, a_txt in [
        ("一方面先看音频降噪采样率方案一", "音频采样采用 16kHz"),
        ("另一方面看看海报排版字号色彩配比", "遵循 60-30-10 配色法则"),
        ("再换个模块梳理数据库备份归档压缩策略", "采用 30 天滚动归档"),
        ("最后总结一下明天的视频口播提纲框架", "控制在两分钟以内"),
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
            foreground_app="1Password 8 · Vault",
        )
        assert priv_res["stored"] is False
        assert priv_res["reason"] == "private_window"

        # Slot conflict revision replaces stale value cleanly
        r1 = engine.remember(
            content="开发仓库在旧的 herdive 目录",
            category="fact",
            slot="active_repo",
            app_scope="Terminal",
            pinned=True,
        )
        assert r1["action"] == "created"

        r2 = engine.remember(
            content="开发主仓库已迁移至 HerLive/HerLive 并统一走 mingfei 分支提 PR",
            category="fact",
            slot="active_repo",
            app_scope="Terminal",
            pinned=True,
        )
        assert r2["action"] == "revised_slot"
        assert r2["entry_id"] == r1["entry_id"]

        digest = engine.build_l1_session_digest()
        assert "HerLive/HerLive" in digest
        assert "旧的 herdive" not in digest

        # Ingest 3 graph-rich turns to trigger automatic STIM -> MTEM flush & heat promotion
        engine.record_turn(
            session_id="s1",
            user_input="我们的 AutoDL 北京 B2 服务器连接 HerLive-LLM-Gateway 和 Strata",
            agent_response="已对接 AutoDL 8443 端口",
            foreground_app="Terminal",
        )
        engine.record_turn(
            session_id="s1",
            user_input="Strata 开启了 live_prefix 和 ReSink 注意力汇聚点保护",
            agent_response="KV 压缩策略已设为 vis_qsa_snap",
            foreground_app="Terminal",
        )
        flush_turn = engine.record_turn(
            session_id="s1",
            user_input="朋友试用包里的部署指南与 AutoDL Strata YAML 保持同步",
            agent_response="已生成部署指南",
            foreground_app="Terminal",
        )
        assert flush_turn["flushed_episode_id"] is not None

        hits = engine.recall("AutoDL Strata 部署端口与 ReSink", app_scope="Terminal", limit=4)
        assert len(hits) >= 1
        assert any("AutoDL" in h.content or "Strata" in h.content for h in hits)
        assert all(h.posterior > 0.0 for h in hits)

        del_res = engine.forget("active_repo")
        assert del_res["deleted"] == 1
    finally:
        engine.close()


def test_worker_jsonrpc_lifecycle_tools_and_verify_plugin(tmp_path: Path) -> None:
    verifier = REPO_ROOT / "skills" / "herlive-plugin-dev" / "scripts" / "verify_plugin.py"
    if verifier.is_file():
        v_proc = subprocess.run(
            [sys.executable, str(verifier), str(PLUGIN_DIR), "--smoke-test"],
            capture_output=True,
            text=True,
            check=False,
        )
        assert v_proc.returncode == 0, v_proc.stderr or v_proc.stdout

    # Validate against HerLive canonical Pydantic PluginManifest if available
    sibling_server = REPO_ROOT.parent / "HerLive" / "server"
    if (sibling_server / "contracts" / "plugins.py").is_file():
        if str(sibling_server) not in sys.path:
            sys.path.insert(0, str(sibling_server))
        contracts_plugins = importlib.import_module("contracts.plugins")
        tomllib = importlib.import_module("tomllib")
        manifest = contracts_plugins.PluginManifest.model_validate(
            tomllib.loads((PLUGIN_DIR / "herlive-plugin.toml").read_text(encoding="utf-8"))
        )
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

    notifications: list[dict] = []

    def rpc_call(req_id: int, method: str, params: dict) -> dict:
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

        rem_res = rpc_call(
            2,
            "tool.execute",
            {
                "tool": "memory_remember",
                "action_id": "D1",
                "generation": 1,
                "args": {
                    "content": "在 VS Code 提交前端代码前必须跑 Desktop/Tablet/Mobile 三端截图自检",
                    "category": "workflow",
                    "slot": "frontend_qa_gate",
                    "app_scope": "VS Code",
                    "pinned": False,
                },
            },
        )
        assert rem_res["status"] == "verified"

        # Switching view to VS Code triggers passive next_turn external_event recall
        notifications.clear()
        rpc_call(
            3,
            "hook.invoke",
            {"hook": "onViewChanged", "payload": {"foreground": "VS Code · SessionWorkspace.tsx"}},
        )
        ext_events = [n for n in notifications if n.get("method") == "session.external_event"]
        assert len(ext_events) == 1
        assert ext_events[0]["params"]["wake_policy"] == "next_turn"
        assert "三端截图自检" in ext_events[0]["params"]["content"]

        # Tool recall returns BMM posterior evidence
        rec_res = rpc_call(
            4,
            "tool.execute",
            {
                "tool": "memory_recall",
                "action_id": "D2",
                "generation": 2,
                "args": {"query": "VS Code 前端代码截图自检规范"},
            },
        )
        assert rec_res["status"] == "verified"
        assert "P=" in rec_res["evidence"]

        # Compaction hook returns pinned_facts
        comp_res = rpc_call(5, "hook.invoke", {"hook": "onBeforeCompact", "payload": {}})
        assert len(comp_res["pinned_facts"]) >= 1

        shut_res = rpc_call(6, "shutdown", {})
        assert shut_res["ok"] is True
    finally:
        proc.terminate()
        proc.wait(timeout=5)
