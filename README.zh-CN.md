# HerLive-Plugins（官方插件库与市场）

[English](README.md) · [在线插件市场](https://herlive.github.io/HerLive-Plugins/) · [`registry.json` 源](https://herlive.github.io/HerLive-Plugins/registry.json)

**HerLive** 官方开源插件注册表、官方样板插件与自升级 AI 插件开发 Skill（`herlive-plugin.toml`, schema v1）。

---

## 公开端点（GitHub Pages 零运维托管）

| 资源 | 地址 |
| --- | --- |
| **交互式插件市场网页** | `https://herlive.github.io/HerLive-Plugins/` |
| **客户端默认官方源（`registry.json`）** | `https://herlive.github.io/HerLive-Plugins/registry.json` |
| **官方插件归档（含 SHA-256 校验）** | `https://herlive.github.io/HerLive-Plugins/packages/<id>-<version>.zip` |
| **自升级 AI 插件开发 Skill** | `https://herlive.github.io/HerLive-Plugins/skills/herlive-plugin-dev/SKILL.md` |

---

## 目录说明

- `plugins/`：官方维护的 10 款生产级插件源码，每次合入 `main` 由 CI 自动校验、打可复现 `.zip` 包并回填 `sha256`：
  - [`acp-agent-workbench`](plugins/acp-agent-workbench/README.zh-CN.md)：**后台 Agent 委派**（真实 ACP JSON-RPC 2.0 客户端 + Claude Code / Codex / Gemini CLI / OpenCode 流式接入、工具调用流、权限审批与语音播报，支持右侧栏与整页视图）。
  - [`session-notes-desk`](plugins/session-notes-desk/README.zh-CN.md)：**会议纪要与待办**（整页式会议纪要、可勾选待办清单、实时摘录通话转写、回传通话与 Markdown 导出）。
  - [`persona-studio`](plugins/persona-studio/README.zh-CN.md)：**助手人设**（8 套实时交互预设：读心快手、谨慎副驾、会议纪要、语音润色、结对工程师、屏幕导师、静默专注与自定义人设，支持实时预览与切换）。
  - [`safety-guard`](plugins/safety-guard/README.zh-CN.md)：**操作安全保护**（80 ms 低延迟 Deny-Overrides 闸门，拦截高危命令与误操作快捷键、守护敏感窗口并提供实时审计与规则演练）。
  - [`browser-cdp-surface`](plugins/browser-cdp-surface/README.zh-CN.md)：**浏览器后台操控**（纯标准库 RFC6455 WebSocket + Chrome DevTools Protocol 驱动，后台操作标签页不抢占本机键鼠）。
  - [`local-inference-presets`](plugins/local-inference-presets/README.zh-CN.md)：**本地模型预设**（Ollama、LM Studio、Apple Silicon MLX-LM、llama.cpp Server、硅基流动与 Groq 一键方言预设）。
  - [`amber-atelier-skin`](plugins/amber-atelier-skin/README.zh-CN.md)：**暖纸琥珀**（暖色纸白 / 深琥珀亮暗语义皮肤）。
  - [`nordic-slate-skin`](plugins/nordic-slate-skin/README.zh-CN.md)：**北欧冷灰**（冰川岩灰 / 深海黛蓝亮暗语义皮肤）。
  - [`cartoon-hand-cursors`](plugins/cartoon-hand-cursors/docs/README.zh-CN.md)：**灵动创意光标库**（9 款双主题 `custom_svg` 创意矢量与像素光标合集：软萌猫爪、星光魔杖、像素小手、AI 协作名牌、滑翔纸飞机、像素黑猫爪、琥珀/冰白流体箭头与极简柔光圆点，主舞台与桌面实时同步）。
  - [`personal-dictionary`](plugins/personal-dictionary/docs/README.zh-CN.md)：**个人热词库**（前置动态热词偏置 + 毫秒级同音/平翘舌/前后鼻音纠错、防误伤语境黑名单、应用作用域词表与隐私安全的自学习推荐，支持主舞台与右侧栏双入口）。
  - [`fluxmem-memory`](plugins/fluxmem-memory/docs/README.zh-CN.md)：**FluxMem 长期记忆**（三层自适应认知记忆 `STIM -> MTEM -> LTSM`，按对话特征动态路由线性链/实体图/主题树，内置 BMM 概率分布门控、槽位冲突修订与零 KV 缓存破坏的双通道召回，支持主舞台与右侧栏双入口）。
- `community/registry.json`：社区认证插件（`verified`）索引，外部开发者只需提 PR 修改此文件即可上架。
- `skills/herlive-plugin-dev/`：支持 2 秒超时 + ETag + SHA-256 自动升级的 AI Agent 插件开发 Skill。
- `web/`：零构建矿物玻璃画廊前端，浏览器直接拉取 `registry.json` 动态渲染中英文检索、封面预览、23 项权限说明与自定义源切换。
- `scripts/`：纯标准库确定性构建器 `build_registry.py` 与校验器 `validate_registry.py`。

---

## 本地构建与预览

```sh
python3 scripts/build_registry.py
python3 -m http.server 8080 --directory dist
```

打开 `http://127.0.0.1:8080/` 即可预览插件市场，也可在 HerLive 客户端左侧栏「插件市场 → 链接安装」粘贴 `http://127.0.0.1:8080/registry.json` 测试一键安装。
