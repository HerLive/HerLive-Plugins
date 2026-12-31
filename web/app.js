const DEFAULT_REGISTRY = "./registry.json";
const DEFAULT_SKILL_URL = new URL("./skills/herlive-plugin-dev/SKILL.md", window.location.href).href;

const I18N = {
  zh: {
    brandTag: "插件市场",
    eyebrow: "OPEN REAL-TIME INTERACTION ECOSYSTEM",
    heroTitle: "HerLive 官方插件市场",
    heroSub:
      "面向实时桌面协作的可插拔表面、外观皮肤、个性化设定、外部工具、安全 Hook 与自定义侧栏。所有官方包均经 CI 自动打包并附带 SHA-256 校验，客户端可直接一键安装。",
    aiTitle: "AI 一键共创插件（自升级 Skill）",
    aiDesc:
      "把下面这句话直接发给 Claude Code / Codex / Cursor / Antigravity，Agent 会自动拉取并升级 herlive-plugin-dev Skill，按最新协议脚手架、实现并冒烟验证你的插件。",
    copyAiPrompt: "复制 AI 开发指令",
    viewSkill: "查看 SKILL.md",
    searchLabel: "搜索插件",
    searchPlaceholder: "搜索插件名称、ID、槽位或权限…",
    sourcePlaceholder: "./registry.json 或自定义 registry.json URL",
    loadSource: "加载源",
    resetSource: "默认源",
    submitPlugin: "提交社区插件 PR",
    allSlots: "全部槽位",
    allTrust: "全部来源",
    official: "官方",
    verified: "社区认证",
    loading: "正在加载插件源…",
    empty: "当前筛选条件下没有匹配的插件。",
    loadError: "加载插件源失败：",
    permissionsTitle: "权限清单",
    copyInstallUrl: "复制安装链接",
    copyCli: "复制 CLI 命令",
    downloadZip: "下载包",
    sourceRepo: "源码",
    copiedUrl: "已复制安装链接，可粘贴到 HerLive「设置 → 插件」直装",
    copiedCli: "已复制 CLI 安装命令",
    copiedPrompt: "已复制 AI 插件开发指令，可直接发送给你的 Agent",
    feedSummary: (shown, total, url) => `显示 ${shown} / ${total} 个插件 · 当前源：${url}`,
    updatedAt: (ts) => (ts ? `更新时间：${ts}` : ""),
    risk: { low: "低风险", medium: "中风险", high: "高风险" },
    slots: {
      skin: "皮肤主题",
      surface: "设备表面",
      personalization: "个性化",
      provider: "模型方言",
      tool_pack: "外部工具",
      hook: "安全 Hook",
      ui: "侧栏 / 弹窗 UI",
    },
    aiPrompt: (skillUrl) =>
      `请先阅读并安装 HerLive 官方插件开发 Skill（${skillUrl}），按 Step 0 运行 scripts/check_update.py 保持最新版本，然后帮我创建一个符合 HerLive schema-v1 规范的插件：[在这里描述你的想法]，最后运行 scripts/verify_plugin.py --smoke-test 校验通过。`,
  },
  en: {
    brandTag: "Plugins",
    eyebrow: "OPEN REAL-TIME INTERACTION ECOSYSTEM",
    heroTitle: "HerLive Official Plugin Registry",
    heroSub:
      "Pluggable surfaces, visual skins, personalization packs, static external tools, real-time HookBus guards, and sandboxed sidebar panels. Official packages ship with CI-generated ZIP archives and SHA-256 digests.",
    aiTitle: "Co-Create Plugins with Any AI Agent (Self-Updating Skill)",
    aiDesc:
      "Send one prompt to Claude Code, Codex, Cursor, or Antigravity. Your agent installs and auto-updates herlive-plugin-dev, scaffolds a schema-v1 plugin, and verifies it with --smoke-test.",
    copyAiPrompt: "Copy AI Dev Prompt",
    viewSkill: "View SKILL.md",
    searchLabel: "Search plugins",
    searchPlaceholder: "Search by name, id, slot, or permission...",
    sourcePlaceholder: "./registry.json or custom registry.json URL",
    loadSource: "Load Feed",
    resetSource: "Default",
    submitPlugin: "Submit Community Plugin PR",
    allSlots: "All Slots",
    allTrust: "All Trust",
    official: "Official",
    verified: "Verified",
    loading: "Loading plugin registry...",
    empty: "No plugins match the current filters.",
    loadError: "Failed to load registry: ",
    permissionsTitle: "Permissions",
    copyInstallUrl: "Copy Install URL",
    copyCli: "Copy CLI",
    downloadZip: "ZIP",
    sourceRepo: "Source",
    copiedUrl: "Copied install URL — paste into HerLive Settings -> Plugins",
    copiedCli: "Copied CLI install command",
    copiedPrompt: "Copied AI plugin dev prompt for your agent",
    feedSummary: (shown, total, url) => `Showing ${shown} / ${total} plugins · Feed: ${url}`,
    updatedAt: (ts) => (ts ? `Updated: ${ts}` : ""),
    risk: { low: "Low", medium: "Medium", high: "High" },
    slots: {
      skin: "Skin",
      surface: "Surface",
      personalization: "Personalization",
      provider: "Provider",
      tool_pack: "Tool Pack",
      hook: "HookBus",
      ui: "Workspace UI",
    },
    aiPrompt: (skillUrl) =>
      `Read and install the official HerLive plugin dev skill (${skillUrl}), run scripts/check_update.py first per Step 0, then scaffold and implement a HerLive schema-v1 plugin for [describe your goal] and verify it with scripts/verify_plugin.py --smoke-test.`,
  },
};

const PERMISSIONS = {
  "context:meta": { risk: "low", zh: "读取会话元数据与指针状态", en: "Read session metadata and pointer phase" },
  "context:transcript": { risk: "medium", zh: "读取实时对话转写与公开发布回复", en: "Read live speech transcript and published replies" },
  "context:notes": { risk: "medium", zh: "读取会话笔记与摘要", en: "Read session notes and summaries" },
  "context:history": { risk: "medium", zh: "读取脱敏后的结构化 L2 因果历史", en: "Read redacted structured L2 causal history" },
  "context:screen": { risk: "high", zh: "按需拉取屏幕画面（密码/隐私窗口自动拒绝）", en: "Pull-only screen frame access (private windows fail closed)" },
  "context:debug_surface": { risk: "medium", zh: "仅开发者模式下只读查看 L1/L2/L3 投影", en: "Read-only L1/L2/L3 projection in developer mode" },
  "surface:provide": { risk: "high", zh: "提供远程或自定义操作表面进程", en: "Provide a remote or custom CUA surface process" },
  "provider:register": { risk: "medium", zh: "注册自定义模型方言与预设", en: "Register custom Talker provider dialects or presets" },
  "skin:provide": { risk: "low", zh: "提供语义配色皮肤（不改指针光学与动效）", en: "Provide semantic workspace palette tokens" },
  "personalization:inject": { risk: "medium", zh: "会话启动时注入有长度上限的个性化提示", en: "Inject bounded session-init custom instructions" },
  "tool:register": { risk: "high", zh: "注册由插件进程执行的静态外部工具", en: "Register static external tools executed by plugin worker" },
  "session:inject_event": { risk: "medium", zh: "向会话追加有界异步外部事件", en: "Append bounded asynchronous ExternalEvent rows" },
  "hook:lifecycle": { risk: "medium", zh: "监听会话开始、压缩与结束生命周期", en: "Subscribe to session start, compaction, and end hooks" },
  "hook:tool_gate": { risk: "high", zh: "审核并拦截桌面或外部工具调用", en: "Gate tool execution (allow, deny, require_approval)" },
  "hook:observe": { risk: "low", zh: "非阻塞异步观测会话运行事件", en: "Fire-and-forget asynchronous session event observation" },
  "ui:header_action": { risk: "low", zh: "在顶栏右上角添加图标与角标", en: "Add top-right header icon and badge" },
  "ui:sidebar": { risk: "low", zh: "在右侧展开可折叠插件侧栏", en: "Open collapsible right-side workspace drawer" },
  "ui:modal": { risk: "low", zh: "打开工作区插件对话框", en: "Open workspace modal dialog" },
  "network:outbound": { risk: "high", zh: "允许插件进程发起外部网络请求", en: "Allow outbound network requests from plugin worker" },
};

const RISK_ORDER = { high: 0, medium: 1, low: 2 };
const SLOTS = ["skin", "surface", "personalization", "provider", "tool_pack", "hook", "ui"];

const state = {
  lang: (navigator.language || "").toLowerCase().startsWith("zh") ? "zh" : "en",
  theme: window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light",
  feedUrl: new URLSearchParams(window.location.search).get("registry") || DEFAULT_REGISTRY,
  registry: null,
  query: "",
  slot: "all",
  trust: "all",
};

const els = {
  langToggle: document.getElementById("langToggle"),
  themeToggle: document.getElementById("themeToggle"),
  searchInput: document.getElementById("searchInput"),
  registryInput: document.getElementById("registryInput"),
  sourceForm: document.getElementById("sourceForm"),
  resetSource: document.getElementById("resetSource"),
  slotFilters: document.getElementById("slotFilters"),
  trustFilters: document.getElementById("trustFilters"),
  feedMeta: document.getElementById("feedMeta"),
  statusBanner: document.getElementById("statusBanner"),
  pluginGrid: document.getElementById("pluginGrid"),
  copySkillPrompt: document.getElementById("copySkillPrompt"),
  toast: document.getElementById("toast"),
};

let toastTimer = 0;
function showToast(message) {
  els.toast.textContent = message;
  els.toast.hidden = false;
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => {
    els.toast.hidden = true;
  }, 2600);
}

async function copyText(text, toastMessage) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(toastMessage);
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    area.remove();
    showToast(toastMessage);
  }
}

function applyTheme() {
  document.documentElement.dataset.theme = state.theme;
  els.themeToggle.textContent = state.theme === "dark" ? "☀" : "☾";
}

function applyLanguage() {
  const t = I18N[state.lang];
  document.documentElement.lang = state.lang === "zh" ? "zh-CN" : "en";
  els.langToggle.textContent = state.lang === "zh" ? "EN" : "中文";
  els.searchInput.placeholder = t.searchPlaceholder;
  els.registryInput.placeholder = t.sourcePlaceholder;
  document.querySelectorAll("[data-i18n]").forEach((node) => {
    const key = node.getAttribute("data-i18n");
    if (key && typeof t[key] === "string") {
      node.textContent = t[key];
    }
  });
  renderFilters();
  renderPlugins();
}

function setBanner(text, isError = false) {
  if (!text) {
    els.statusBanner.hidden = true;
    els.statusBanner.textContent = "";
    els.statusBanner.classList.remove("error");
    return;
  }
  els.statusBanner.hidden = false;
  els.statusBanner.textContent = text;
  els.statusBanner.classList.toggle("error", isError);
}

function renderFilters() {
  const t = I18N[state.lang];
  els.slotFilters.replaceChildren();
  const makeChip = (label, active, onClick) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "chip";
    btn.textContent = label;
    btn.setAttribute("aria-pressed", String(active));
    btn.addEventListener("click", onClick);
    return btn;
  };

  els.slotFilters.appendChild(
    makeChip(t.allSlots, state.slot === "all", () => {
      state.slot = "all";
      renderFilters();
      renderPlugins();
    }),
  );
  for (const slot of SLOTS) {
    els.slotFilters.appendChild(
      makeChip(t.slots[slot] || slot, state.slot === slot, () => {
        state.slot = slot;
        renderFilters();
        renderPlugins();
      }),
    );
  }

  els.trustFilters.replaceChildren(
    makeChip(t.allTrust, state.trust === "all", () => {
      state.trust = "all";
      renderFilters();
      renderPlugins();
    }),
    makeChip(t.official, state.trust === "official", () => {
      state.trust = "official";
      renderFilters();
      renderPlugins();
    }),
    makeChip(t.verified, state.trust === "verified", () => {
      state.trust = "verified";
      renderFilters();
      renderPlugins();
    }),
  );
}

function highestPermissionRisk(perms) {
  let best = "low";
  for (const id of perms) {
    const risk = PERMISSIONS[id]?.risk || "high";
    if (RISK_ORDER[risk] < RISK_ORDER[best]) best = risk;
  }
  return best;
}

function renderPlugins() {
  const t = I18N[state.lang];
  els.pluginGrid.replaceChildren();
  if (!state.registry) return;

  const all = Array.isArray(state.registry.plugins) ? state.registry.plugins : [];
  const needle = state.query.trim().toLowerCase();
  const hashId = decodeURIComponent((window.location.hash || "").replace(/^#/, ""));

  const filtered = all.filter((entry) => {
    if (state.slot !== "all" && !(entry.slots || []).includes(state.slot)) return false;
    if (state.trust !== "all" && entry.trust !== state.trust) return false;
    if (!needle) return true;
    const hay = [
      entry.id,
      entry.name,
      entry.description,
      entry.author,
      ...(entry.slots || []),
      ...(entry.permissions || []),
    ]
      .join(" ")
      .toLowerCase();
    return hay.includes(needle);
  });

  const displayUrl = state.registry.registry_url || state.feedUrl;
  els.feedMeta.replaceChildren();
  const left = document.createElement("span");
  left.textContent = t.feedSummary(filtered.length, all.length, displayUrl);
  const right = document.createElement("span");
  right.textContent = t.updatedAt(state.registry.generated_at || "");
  els.feedMeta.append(left, right);

  if (filtered.length === 0) {
    setBanner(t.empty, false);
    return;
  }
  setBanner("");

  for (const entry of filtered) {
    const card = document.createElement("article");
    card.className = "plugin-card" + (hashId && hashId === entry.id ? " highlighted" : "");
    card.id = entry.id;

    const head = document.createElement("div");
    head.className = "card-head";
    const titleWrap = document.createElement("div");
    const h2 = document.createElement("h2");
    h2.className = "card-title";
    h2.textContent = `${entry.name} · v${entry.version}`;
    const sub = document.createElement("p");
    sub.className = "card-id";
    sub.textContent = `${entry.id} · ${entry.author || "Community"}`;
    titleWrap.append(h2, sub);

    const trust = document.createElement("span");
    trust.className = `trust-badge trust-${entry.trust === "official" ? "official" : "verified"}`;
    trust.textContent = entry.trust === "official" ? t.official : t.verified;
    head.append(titleWrap, trust);

    const desc = document.createElement("p");
    desc.className = "card-desc";
    desc.textContent = entry.description || "";

    const tagRow = document.createElement("div");
    tagRow.className = "tag-row";
    for (const slot of entry.slots || []) {
      const span = document.createElement("span");
      span.className = "slot-tag";
      span.textContent = t.slots[slot] || slot;
      tagRow.appendChild(span);
    }

    const perms = Array.isArray(entry.permissions) ? entry.permissions : [];
    const maxRisk = highestPermissionRisk(perms);
    const details = document.createElement("details");
    details.className = "perm-details";
    const summary = document.createElement("summary");
    const sumLabel = document.createElement("span");
    sumLabel.textContent = `${t.permissionsTitle} (${perms.length})`;
    const riskBadge = document.createElement("span");
    riskBadge.className = `risk-pill risk-${maxRisk}`;
    riskBadge.textContent = t.risk[maxRisk];
    summary.append(sumLabel, riskBadge);
    details.appendChild(summary);

    const list = document.createElement("ul");
    list.className = "perm-list";
    const sortedPerms = [...perms].sort(
      (a, b) =>
        RISK_ORDER[PERMISSIONS[a]?.risk || "high"] - RISK_ORDER[PERMISSIONS[b]?.risk || "high"],
    );
    for (const permId of sortedPerms) {
      const meta = PERMISSIONS[permId] || {
        risk: "high",
        zh: "未知扩展权限，请核实来源。",
        en: "Unknown extension permission.",
      };
      const li = document.createElement("li");
      li.className = "perm-item";
      const liHead = document.createElement("div");
      liHead.className = "perm-item-head";
      const code = document.createElement("code");
      code.textContent = permId;
      const badge = document.createElement("span");
      badge.className = `risk-pill risk-${meta.risk}`;
      badge.textContent = t.risk[meta.risk];
      liHead.append(code, badge);
      const liDesc = document.createElement("span");
      liDesc.className = "perm-item-desc";
      liDesc.textContent = meta[state.lang];
      li.append(liHead, liDesc);
      list.appendChild(li);
    }
    details.appendChild(list);

    const installTarget = entry.archive_url || entry.source_url;
    const cliParts = ["python server/app.py plugin install", JSON.stringify(installTarget)];
    if (entry.sha256) cliParts.push("--sha256", entry.sha256);
    const cliCmd = cliParts.join(" ");

    const actions = document.createElement("div");
    actions.className = "card-actions";

    const copyUrlBtn = document.createElement("button");
    copyUrlBtn.type = "button";
    copyUrlBtn.className = "btn-primary";
    copyUrlBtn.textContent = t.copyInstallUrl;
    copyUrlBtn.addEventListener("click", () => void copyText(installTarget, t.copiedUrl));
    actions.appendChild(copyUrlBtn);

    const copyCliBtn = document.createElement("button");
    copyCliBtn.type = "button";
    copyCliBtn.className = "btn-secondary";
    copyCliBtn.textContent = t.copyCli;
    copyCliBtn.addEventListener("click", () => void copyText(cliCmd, t.copiedCli));
    actions.appendChild(copyCliBtn);

    if (entry.archive_url && /^https?:\/\//i.test(entry.archive_url)) {
      const dl = document.createElement("a");
      dl.className = "btn-ghost";
      dl.href = entry.archive_url;
      dl.textContent = t.downloadZip;
      actions.appendChild(dl);
    }

    if (entry.source_url && /^https?:\/\//i.test(entry.source_url)) {
      const src = document.createElement("a");
      src.className = "btn-ghost";
      src.href = entry.source_url;
      src.target = "_blank";
      src.rel = "noopener noreferrer";
      src.textContent = t.sourceRepo;
      actions.appendChild(src);
    }

    card.append(head, desc, tagRow, details);
    if (entry.sha256) {
      const digest = document.createElement("div");
      digest.className = "digest-line";
      digest.title = `SHA-256: ${entry.sha256}`;
      digest.textContent = `sha256:${entry.sha256}`;
      card.appendChild(digest);
    }
    card.appendChild(actions);
    els.pluginGrid.appendChild(card);
  }
}

async function loadRegistry(url) {
  const t = I18N[state.lang];
  state.feedUrl = url.trim() || DEFAULT_REGISTRY;
  els.registryInput.value = state.feedUrl;
  setBanner(t.loading, false);
  try {
    const resp = await fetch(state.feedUrl, { cache: "no-store" });
    if (!resp.ok) {
      throw new Error(`HTTP ${resp.status} ${resp.statusText}`);
    }
    const data = await resp.json();
    if (!data || data.schema_version !== 1 || !Array.isArray(data.plugins)) {
      throw new Error("Invalid registry schema (expected schema_version=1 and plugins[])");
    }
    state.registry = data;
    setBanner("");
    renderPlugins();
  } catch (err) {
    state.registry = null;
    els.pluginGrid.replaceChildren();
    setBanner(`${t.loadError}${err instanceof Error ? err.message : String(err)}`, true);
  }
}

els.langToggle.addEventListener("click", () => {
  state.lang = state.lang === "zh" ? "en" : "zh";
  applyLanguage();
});

els.themeToggle.addEventListener("click", () => {
  state.theme = state.theme === "dark" ? "light" : "dark";
  applyTheme();
});

els.searchInput.addEventListener("input", () => {
  state.query = els.searchInput.value;
  renderPlugins();
});

els.sourceForm.addEventListener("submit", (event) => {
  event.preventDefault();
  void loadRegistry(els.registryInput.value);
});

els.resetSource.addEventListener("click", () => {
  void loadRegistry(DEFAULT_REGISTRY);
});

els.copySkillPrompt.addEventListener("click", () => {
  const t = I18N[state.lang];
  void copyText(t.aiPrompt(DEFAULT_SKILL_URL), t.copiedPrompt);
});

window.addEventListener("hashchange", renderPlugins);

applyTheme();
applyLanguage();
void loadRegistry(state.feedUrl);
