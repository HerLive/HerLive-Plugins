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

- `plugins/`：官方维护的插件源码，每次合入 `main` 由 CI 自动校验、打可复现 `.zip` 包并回填 `sha256`：
  - [`amber-atelier-skin`](plugins/amber-atelier-skin/README.md)：暖色亮/暗语义配色皮肤。
  - [`task-radar-assistant`](plugins/task-radar-assistant/README.md)：全功能样板（个性化 + 外部工具 + `HookBus` 门禁 + 声明式/HTML 沙箱右侧栏 + 异步 `ExternalEvent` 回流）。
  - [`echo-remote-surface`](plugins/echo-remote-surface/README.md)：语言无关 JSON-RPC 2.0 远程设备 Surface 模板。
- `community/registry.json`：社区认证插件（`verified`）索引，外部开发者只需提 PR 修改此文件即可上架。
- `skills/herlive-plugin-dev/`：支持 2 秒超时 + ETag + SHA-256 自动升级的 AI Agent 插件开发 Skill。
- `web/`：零构建动态前端，浏览器直接拉取 `registry.json` 动态渲染搜索、筛选、权限说明与自定义源切换。
- `scripts/`：纯标准库确定性构建器 `build_registry.py` 与校验器 `validate_registry.py`。

---

## 本地构建与预览

```sh
python3 scripts/build_registry.py
python3 -m http.server 8080 --directory dist
```

打开 `http://127.0.0.1:8080/` 即可预览插件市场，也可在 HerLive 客户端「设置 → 插件」粘贴 `http://127.0.0.1:8080/registry.json` 测试一键安装。
