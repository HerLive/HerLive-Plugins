import { renderMarkdown } from "./markdown.js";

const $ = (id) => document.getElementById(id);
const DEFAULT_REGISTRY = new URL("./registry.json", location.href).href;

const I18N = {
  zh: {
    brand: "· 插件",
    submit: "提交插件",
    switchFeed: "切换源",
    custom: "自定义源",
    load: "加载源",
    reset: "恢复官方源",
    light: "浅色",
    dark: "深色",
    categories: "插件分类",
    all: "全部",
    productivity: "效率",
    appearance: "外观",
    model: "模型",
    devices: "设备",
    tools: "工具",
    search: "搜索插件",
    loading: "正在加载插件源…",
    empty: "没有找到相关插件",
    clear: "查看全部",
    error: "无法读取插件源，请检查地址和 registry.json 格式。",
    retry: "重试",
    official: "官方",
    verified: "认证",
    external: "外部",
    view: "查看",
    details: "插件详情",
    close: "关闭",
    community: "社区作者",
    source: "源码 ↗",
    guide: "使用说明",
    readmeLoading: "正在加载插件说明…",
    readmeError: "暂无法加载详细说明。",
    zoomPreview: "点击放大预览",
    imagePreview: "图片预览",
    audit: "权限清单",
    none: "未声明权限",
    unknown: "未知权限，请向作者核实用途。",
    risk: { low: "低风险", medium: "中风险", high: "高风险" },
    missing: "未提供",
    install: "复制安装链接",
    cli: "复制 CLI 命令",
    download: "下载 .zip",
    copiedUrl: "已复制安装链接，可粘贴到 HerLive 插件市场的「链接安装」中",
    copiedCli: "已复制 CLI 安装命令",
    manual: "无法访问剪贴板，请手动复制下方内容。",
    aiTitle: "用 AI 编写插件",
    copyPrompt: "复制 Skill 指令",
    copiedPrompt: "已复制 Skill 指令，可直接发给 AI 助手",
    prompt: (url) =>
      `请先阅读并安装 HerLive 官方插件开发 Skill（${url}），按 Step 0 运行 scripts/check_update.py 保持最新版本，然后帮我创建一个符合 HerLive schema-v1 规范的插件：[在这里描述你的想法]，最后运行 scripts/verify_plugin.py --smoke-test 校验通过。`,
  },
  en: {
    brand: "· Plugins",
    submit: "Submit plugin",
    switchFeed: "Switch feed",
    custom: "Custom feed",
    load: "Load feed",
    reset: "Use official feed",
    light: "Light",
    dark: "Dark",
    categories: "Plugin categories",
    all: "All",
    productivity: "Productivity",
    appearance: "Appearance",
    model: "Model",
    devices: "Device",
    tools: "Tools",
    search: "Search plugins",
    loading: "Loading plugins…",
    empty: "No matching plugins",
    clear: "Show all",
    error: "Couldn’t load this feed. Check the URL and registry.json format.",
    retry: "Retry",
    official: "Official",
    verified: "Verified",
    external: "External",
    view: "View",
    details: "Plugin details",
    close: "Close",
    community: "Community",
    source: "Source ↗",
    guide: "Documentation",
    readmeLoading: "Loading documentation…",
    readmeError: "Documentation is temporarily unavailable.",
    zoomPreview: "Click to enlarge preview",
    imagePreview: "Image preview",
    audit: "Permissions",
    none: "No permissions declared",
    unknown: "Unknown permission. Check with the author before installing.",
    risk: { low: "Low", medium: "Medium", high: "High" },
    missing: "Unavailable",
    install: "Copy Install URL",
    cli: "Copy CLI Command",
    download: "Download .zip",
    copiedUrl: "Install URL copied. Paste it into Install by URL in HerLive’s Plugin Marketplace.",
    copiedCli: "CLI command copied",
    manual: "Clipboard access is unavailable. Copy the text below.",
    aiTitle: "Build plugins with AI",
    copyPrompt: "Copy Skill prompt",
    copiedPrompt: "Skill prompt copied for your AI assistant",
    prompt: (url) =>
      `Read and install the official HerLive plugin development skill (${url}), run scripts/check_update.py first per Step 0, then scaffold and implement a HerLive schema-v1 plugin for [describe your goal] and verify it with scripts/verify_plugin.py --smoke-test.`,
  },
};

const PERMISSIONS = {
  "context:meta": {
    risk: "low",
    zh: "读取会话基本信息和指针状态",
    en: "Read basic session details and pointer status",
  },
  "context:transcript": {
    risk: "medium",
    zh: "读取实时语音转写和已发布的回复",
    en: "Read live speech transcripts and published replies",
  },
  "context:notes": { risk: "medium", zh: "读取会话笔记与摘要", en: "Read session notes and summaries" },
  "context:history": {
    risk: "high",
    zh: "读取隐去敏感信息的会话操作记录",
    en: "Read session activity with sensitive details removed",
  },
  "context:screen": {
    risk: "high",
    zh: "按需读取屏幕画面，密码和隐私窗口除外",
    en: "Request screen images, excluding password and private windows",
  },
  "context:debug_surface": {
    risk: "high",
    zh: "在开发者模式下查看会话调试信息",
    en: "View session diagnostics in developer mode",
  },
  "surface:provide": {
    risk: "high",
    zh: "运行程序，接入远程设备或自定义操作界面",
    en: "Run a process to connect a remote device or custom desktop",
  },
  "provider:register": {
    risk: "medium",
    zh: "添加模型服务的接口和预设",
    en: "Add model provider formats and presets",
  },
  "skin:provide": { risk: "low", zh: "更改工作区配色", en: "Change workspace colors" },
  "pointer:provide": {
    risk: "low",
    zh: "提供光标外观、物理手感和点击特效包",
    en: "Provide custom pointer appearances, physics, and tap effects",
  },
  "personalization:inject": {
    risk: "medium",
    zh: "在会话开始时加入自定义指令",
    en: "Add custom instructions when a session starts",
  },
  "tool:register": {
    risk: "high",
    zh: "添加由插件进程执行的工具",
    en: "Add tools that run in the plugin process",
  },
  "session:inject_event": {
    risk: "high",
    zh: "向当前会话发送外部事件",
    en: "Send external events into the current session",
  },
  "hook:lifecycle": {
    risk: "medium",
    zh: "获知会话何时开始、压缩或结束",
    en: "Receive notifications when a session starts, is condensed, or ends",
  },
  "hook:tool_gate": {
    risk: "high",
    zh: "允许、拦截工具调用或要求操作前确认",
    en: "Allow, block, or require approval for tool calls",
  },
  "hook:observe": { risk: "low", zh: "接收会话运行中的事件通知", en: "Observe events during a session" },
  "ui:header_action": {
    risk: "low",
    zh: "在工作区顶栏添加按钮与角标",
    en: "Add a button and badge to the workspace header",
  },
  "ui:sidebar": {
    risk: "low",
    zh: "在工作区右侧显示插件侧栏",
    en: "Show a plugin sidebar on the right of the workspace",
  },
  "ui:modal": { risk: "low", zh: "打开工作区插件对话框", en: "Open a dialog in the workspace" },
  "ui:stage": {
    risk: "medium",
    zh: "在主工作区整页显示插件界面",
    en: "Take over the main workspace with a full-page plugin view",
  },
  "ui:activity_tray": {
    risk: "low",
    zh: "在顶栏与悬浮橱窗展示后台会话进度及审批",
    en: "Show live background activity pills and quick-reply popovers in the header and floating dock",
  },
  "asr:lexicon": {
    risk: "low",
    zh: "提供个人语音热词与近音纠错词表（不接触原始音频）",
    en: "Provide custom speech hotwords and phonetic corrections without accessing raw audio",
  },
  "session:user_input": {
    risk: "high",
    zh: "代表用户向实时会话注入文字输入",
    en: "Submit user text messages directly into the live session",
  },
  "audio:bridge": {
    risk: "high",
    zh: "桥接远端音频上行或下行通道",
    en: "Bridge remote uplink or downlink audio streams",
  },
  "network:outbound": {
    risk: "high",
    zh: "允许插件进程向外部网络发送请求",
    en: "Send network requests from the plugin process",
  },
};

const HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/;
const CANONICAL_SLOTS = new Set([
  "skin",
  "pointer",
  "surface",
  "provider",
  "audio",
  "hook",
  "personalization",
  "ui",
  "tool_pack",
]);

const initialFeed = new URLSearchParams(location.search).get("registry") || DEFAULT_REGISTRY;
const state = {
  lang: navigator.language.toLowerCase().startsWith("zh") ? "zh" : "en",
  dark: matchMedia("(prefers-color-scheme: dark)").matches,
  category: "all",
  feed: initialFeed,
  customFeed: initialFeed !== DEFAULT_REGISTRY,
  feedBase: location.href,
  siteBase: "",
  plugins: [],
  status: "loading",
};

function webUrl(value, base) {
  if (typeof value !== "string" || !value.trim()) return null;
  try {
    const url = new URL(value, base);
    if (!["https:", "http:"].includes(url.protocol) || url.username || url.password) return null;
    return url;
  } catch {
    return null;
  }
}

function rewriteSiteAsset(url, base, siteBase) {
  if (!url) return null;
  if (state.feed === DEFAULT_REGISTRY && siteBase && url.href.startsWith(siteBase)) {
    const rel = url.href.slice(siteBase.length);
    if (/^(?:docs|media|covers)\//.test(rel)) {
      return webUrl("./" + rel, base) || url;
    }
  }
  return url;
}

function safeHex(value) {
  return typeof value === "string" && HEX_COLOR_RE.test(value.trim()) ? value.trim() : "";
}

function parseI18n(raw, base, siteBase) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out = {};
  for (const [locale, entry] of Object.entries(raw)) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) continue;
    const name = typeof entry.name === "string" ? entry.name.trim() : "";
    const description = typeof entry.description === "string" ? entry.description.trim() : "";
    const readme_url = rewriteSiteAsset(webUrl(entry.readme_url, base), base, siteBase)?.href || null;
    if (name || description || readme_url) out[locale] = { name, description, readme_url };
  }
  return out;
}

function parseArtwork(raw, base, siteBase) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const coverUrl = rewriteSiteAsset(webUrl(raw.cover_url, base), base, siteBase)?.href || null;
  const coverDarkUrl =
    rewriteSiteAsset(webUrl(raw.cover_dark_url, base), base, siteBase)?.href || null;
  const tone = safeHex(raw.tone);
  const tint = safeHex(raw.tint);
  if (!coverUrl && !coverDarkUrl && !tone && !tint) return null;
  return { coverUrl, coverDarkUrl, tone, tint };
}

function normalizeWebSlot(slot) {
  return CANONICAL_SLOTS.has(slot) ? slot : null;
}

function resolveSlotCategory(slots) {
  const present = new Set();
  for (const slot of slots) {
    const normalized = normalizeWebSlot(slot);
    if (normalized) present.add(normalized);
  }
  if (present.has("skin") || present.has("pointer")) return { category: "appearance", art: "cursor" };
  if (present.has("surface")) return { category: "devices", art: "remote" };
  if (present.has("provider")) return { category: "model", art: "layers" };
  if (present.has("personalization")) return { category: "productivity", art: "messages" };
  if (present.has("ui") && present.has("tool_pack")) return { category: "productivity", art: "messages" };
  if (present.has("hook")) return { category: "tools", art: "layers" };
  if (present.has("ui")) return { category: "productivity", art: "messages" };
  return { category: "tools", art: "layers" };
}

function parsePlugin(entry, base, siteBase) {
  const { id, name, version, slots = [], permissions = [], description = "", author = "" } = entry;
  if (
    ![id, name, version, description, author].every((value) => typeof value === "string") ||
    !/^[a-z0-9][a-z0-9._-]{0,63}$/.test(id) ||
    !name.trim() ||
    !version.trim() ||
    ![slots, permissions].every(
      (list) => Array.isArray(list) && list.every((item) => typeof item === "string"),
    ) ||
    (entry.sha256 != null && (typeof entry.sha256 !== "string" || !/^[a-f0-9]{64}$/.test(entry.sha256)))
  )
    throw new Error("Invalid plugin metadata");

  // A custom feed can reuse an official ID; never confer official trust to custom feeds.
  const officialFeed = !state.customFeed;
  const trust = officialFeed && ["official", "verified"].includes(entry.trust) ? entry.trust : "external";
  const { category, art } = resolveSlotCategory(slots);
  const source = webUrl(entry.source_url, base);
  const archive = webUrl(entry.archive_url, base);
  const readme_url = rewriteSiteAsset(webUrl(entry.readme_url, base), base, siteBase)?.href || null;
  return {
    id,
    name,
    version,
    description,
    author,
    permissions,
    slots,
    trust,
    source,
    archive,
    readme_url,
    digest: entry.sha256,
    i18n: parseI18n(entry.i18n, base, siteBase),
    artwork: parseArtwork(entry.artwork, base, siteBase),
    category,
    art,
  };
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function createOfficialBadge(label, { iconOnly = false } = {}) {
  const badge = element("span", "", "official-badge");
  if (iconOnly) {
    badge.title = label;
    badge.setAttribute("aria-label", label);
  }
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "official-badge-icon");
  svg.setAttribute("width", "13");
  svg.setAttribute("height", "13");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  const shield = document.createElementNS(svg.namespaceURI, "path");
  shield.setAttribute(
    "d",
    "M12 2.75 19 5.5v5.5c0 4.6-3 8.1-7 9.75-4-1.65-7-5.15-7-9.75V5.5Z",
  );
  const check = document.createElementNS(svg.namespaceURI, "path");
  check.setAttribute("d", "m9 12 2 2 4-4");
  svg.append(shield, check);
  badge.append(svg);
  if (!iconOnly) badge.append(element("span", label));
  return badge;
}

function fallbackSvg(art) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 120 120");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + art);
  svg.append(use);
  return svg;
}

function artwork(plugin) {
  const cover = element("span", "", `art ${plugin.art}`);
  if (plugin.artwork?.tone) cover.style.setProperty("--tone", plugin.artwork.tone);
  if (plugin.artwork?.tint) cover.style.setProperty("--tint", plugin.artwork.tint);
  const imgUrl = state.dark
    ? plugin.artwork?.coverDarkUrl || plugin.artwork?.coverUrl
    : plugin.artwork?.coverUrl || plugin.artwork?.coverDarkUrl;
  if (imgUrl) {
    const img = document.createElement("img");
    img.className = "cover-img";
    img.src = imgUrl;
    img.alt = "";
    img.loading = "lazy";
    img.decoding = "async";
    img.onerror = () => {
      cover.classList.add("art-fallback");
      cover.replaceChildren(fallbackSvg(plugin.art));
    };
    cover.append(img);
    return cover;
  }
  cover.classList.add("art-fallback");
  cover.append(fallbackSvg(plugin.art));
  return cover;
}

function pickLocale(map, lang) {
  if (!map) return null;
  const target = lang === "zh" ? "zh-cn" : "en";
  const base = lang;
  for (const [k, v] of Object.entries(map)) {
    if (k.toLowerCase() === target) return v;
  }
  for (const [k, v] of Object.entries(map)) {
    if (k.toLowerCase() === base) return v;
  }
  for (const [k, v] of Object.entries(map)) {
    if (k.toLowerCase().startsWith(base + "-")) return v;
  }
  return null;
}

function localized(plugin) {
  const loc = pickLocale(plugin.i18n, state.lang);
  return {
    name: loc?.name || plugin.name,
    description: loc?.description || plugin.description,
  };
}

function renderGallery() {
  const t = I18N[state.lang];
  const grid = $("pluginGrid");
  const banner = $("statusBanner");
  grid.replaceChildren();
  banner.replaceChildren();
  for (const tab of document.querySelectorAll(".tabs button")) {
    tab.setAttribute("aria-pressed", String(tab.dataset.i18n === state.category));
  }
  const custom = state.customFeed;
  $("feedInfo").hidden = !custom;
  $("feedInfo").textContent = custom ? `${t.custom} · ${webUrl(state.feed)?.host || "—"}` : "";
  const query = $("searchInput").value.trim().toLowerCase();
  for (const plugin of state.plugins) {
    if (state.category !== "all" && state.category !== plugin.category) continue;
    const { name, description } = localized(plugin);
    const i18nTerms = Object.values(plugin.i18n || {}).flatMap((item) => [
      item.name || "",
      item.description || "",
    ]);
    const terms = [
      plugin.id,
      plugin.name,
      name,
      plugin.description,
      description,
      ...i18nTerms,
      plugin.author,
      t[plugin.category],
      t[plugin.trust],
      plugin.trust,
      ...plugin.slots,
      ...plugin.permissions,
    ];
    if (query && !terms.join(" ").toLowerCase().includes(query)) continue;

    const card = element("a", "", "card");
    card.href = "#" + plugin.id;
    card.onclick = (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      history.pushState({ fromGallery: true }, "", card.href);
      syncDrawer();
    };
    const body = element("span", "", "card-body");
    const head = element("span", "", "card-head");
    const identity = element("span", "", "card-identity");
    identity.append(element("strong", name));
    if (plugin.trust === "official" && !state.customFeed) {
      identity.append(createOfficialBadge(t.official, { iconOnly: true }));
    } else if (plugin.trust === "verified" && !state.customFeed) {
      identity.append(element("span", t.verified, "trust-tag"));
    }
    identity.append(element("span", t[plugin.category], "cat-meta"));
    head.append(identity, element("span", t.view, "view"));
    body.append(head, element("p", description || plugin.id, "card-desc"));
    card.append(artwork(plugin), body);
    grid.append(card);
  }
  if (grid.childElementCount) return;
  banner.textContent = t[state.status || "empty"];
  if (state.status === "loading") return;
  const retry = state.status === "error";
  if (!retry && !query && state.category === "all") return;
  const button = element("button", retry ? t.retry : t.clear);
  button.onclick = () => {
    if (retry) return loadRegistry(state.feed);
    $("searchInput").value = "";
    state.category = "all";
    renderGallery();
  };
  banner.append(button);
}

const drawer = $("drawer");
const lightbox = $("lightbox");
const readmeCache = new Map();
let readmePending;
let readmeToken = 0;
let activeDrawerKey = "";
let toastTimer;

function openLightbox(url, caption) {
  const t = I18N[state.lang];
  const img = $("lightboxImg");
  img.src = url;
  img.alt = caption || t.imagePreview;
  $("lightboxCaption").textContent = caption || t.imagePreview;
  if (!lightbox.open) lightbox.showModal();
}

function resolveMarkdownAsset(rawUrl, baseUrl) {
  const parsed = webUrl(rawUrl, baseUrl);
  return rewriteSiteAsset(parsed, state.feedBase, state.siteBase)?.href || null;
}

function renderPluginMarkdown(markdown, baseUrl) {
  return renderMarkdown(markdown, {
    baseUrl,
    resolveAsset: resolveMarkdownAsset,
    resolveLink: (rawUrl, base) => webUrl(rawUrl, base)?.href || null,
    zoomLabel: I18N[state.lang].zoomPreview,
    onOpenImage: openLightbox,
  });
}

function cancelReadmeLoad() {
  readmeToken++;
  readmePending?.abort();
  readmePending = null;
}

async function loadPluginReadme(plugin) {
  const section = $("readmeSection");
  const content = $("readmeContent");
  const t = I18N[state.lang];
  section.setAttribute("aria-label", t.guide);
  const loc = pickLocale(plugin.i18n, state.lang);
  const readmeUrl = loc?.readme_url || plugin.readme_url;
  const key = `${plugin.id}|${state.lang}|${readmeUrl || ""}`;

  if (!readmeUrl) {
    cancelReadmeLoad();
    activeDrawerKey = key;
    section.hidden = true;
    content.replaceChildren();
    return;
  }

  if (key === activeDrawerKey && !section.hidden && content.childElementCount) return;

  cancelReadmeLoad();
  activeDrawerKey = key;
  section.hidden = false;

  if (readmeCache.has(readmeUrl)) {
    const cached = readmeCache.get(readmeUrl);
    content.replaceChildren(renderPluginMarkdown(cached.text, cached.baseUrl));
    return;
  }

  content.replaceChildren(element("p", t.readmeLoading, "md-status"));
  const token = readmeToken;
  const controller = new AbortController();
  readmePending = controller;
  try {
    const response = await fetch(readmeUrl, {
      signal: controller.signal,
      cache: "no-store",
      credentials: "omit",
      referrerPolicy: "no-referrer",
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const text = await response.text();
    if (controller.signal.aborted || token !== readmeToken) return;
    const baseUrl = response.url || readmeUrl;
    readmeCache.set(readmeUrl, { text, baseUrl });
    content.replaceChildren(renderPluginMarkdown(text, baseUrl));
  } catch (error) {
    if (controller.signal.aborted || token !== readmeToken) return;
    console.warn("Failed to load plugin README", error);
    content.replaceChildren(element("p", t.readmeError, "md-status"));
  }
}

async function copyText(text, message) {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    $("copyField").value = text;
    $("manual").showModal();
    $("copyField").select();
    return;
  }
  // Modal dialogs make nodes outside the top layer inert, including live regions.
  const toast = $("toast");
  (drawer.open ? drawer : document.body).append(toast);
  toast.hidden = false;
  toast.textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toast.hidden = true;
  }, 2400);
}

function renderPermissions(permissions) {
  const t = I18N[state.lang];
  const list = $("permissions");
  list.replaceChildren();
  $("audit").open = false;
  $("auditTitle").textContent = `${t.audit} (${permissions.length})`;
  const risks = ["high", "medium", "low"];
  const entries = permissions.map((id) => {
    const meta = Object.hasOwn(PERMISSIONS, id) ? PERMISSIONS[id] : null;
    return { id, risk: meta?.risk || "high", label: meta?.[state.lang] || t.unknown };
  });
  entries.sort((a, b) => risks.indexOf(a.risk) - risks.indexOf(b.risk));
  for (const { id, risk, label } of entries) {
    const row = element("li");
    row.append(element("span", t.risk[risk], "risk " + risk), element("code", id), element("p", label));
    list.append(row);
  }
  if (!entries.length) list.append(element("li", t.none));
}

function syncDrawer() {
  let id;
  try {
    id = decodeURIComponent(location.hash.slice(1));
  } catch {
    // Malformed fragments must not prevent the rest of the gallery from loading.
    id = "";
  }
  const plugin = state.plugins.find((item) => item.id === id);
  if (!plugin) {
    cancelReadmeLoad();
    activeDrawerKey = "";
    if (lightbox.open) lightbox.close();
    if (drawer.open) drawer.close();
    return;
  }
  const prevPluginId = activeDrawerKey.split("|")[0];
  const t = I18N[state.lang];
  const { name, description } = localized(plugin);
  const { archive, source, digest } = plugin;
  const isOfficial = plugin.trust === "official" && !state.customFeed;
  $("drawerHeading").textContent = !state.customFeed ? t.details : $("feedInfo").textContent;
  $("preview").replaceChildren(artwork(plugin));
  $("pluginName").textContent = name;
  const badgeHost = $("drawerBadge");
  badgeHost.replaceChildren();
  if (isOfficial) {
    badgeHost.append(createOfficialBadge(t.official));
    badgeHost.hidden = false;
  } else {
    badgeHost.hidden = true;
  }
  $("description").textContent = description;
  const bylineParts = [plugin.author || t.community, `v${plugin.version}`, t[plugin.category]];
  if (!isOfficial) bylineParts.push(t[plugin.trust]);
  $("author").textContent = bylineParts.join(" · ");
  $("source").hidden = !source;
  $("source").textContent = (source?.hostname === "github.com" ? "GitHub " : "") + t.source;
  if (source) $("source").href = source.href;
  else $("source").removeAttribute("href");
  loadPluginReadme(plugin);
  renderPermissions(plugin.permissions);
  $("digest").textContent = digest || t.missing;
  $("download").hidden = !archive;
  if (archive) $("download").href = archive.href;
  else $("download").removeAttribute("href");
  const target = (archive || source)?.href;
  $("copyInstall").hidden = $("copyCli").hidden = !target;
  if (target) {
    // Single-quote shell arguments so a feed URL cannot expand shell expressions.
    const quoted = "'" + target.replaceAll("'", "'\\''") + "'";
    const verify = archive && digest ? " --sha256 " + digest : "";
    $("copyInstall").onclick = () => copyText(target, t.copiedUrl);
    $("copyCli").onclick = () =>
      copyText(`python server/app.py plugin install ${quoted}${verify}`, t.copiedCli);
  }
  $("toast").hidden = true;
  const wasOpen = drawer.open;
  if (!wasOpen) drawer.showModal();
  if (!wasOpen || prevPluginId !== plugin.id) drawer.scrollTop = 0;
}

function setSwitcher(open) {
  $("sourceForm").hidden = !open;
  $("sourceToggle").setAttribute("aria-expanded", String(open));
  if (open) {
    $("registryInput").value = state.feed === DEFAULT_REGISTRY ? "" : state.feed;
    $("registryInput").focus();
  }
}

let pending;
async function loadRegistry(value) {
  pending?.abort();
  pending = new AbortController();
  cancelReadmeLoad();
  readmeCache.clear();
  activeDrawerKey = "";
  const { signal } = pending;
  const feed = webUrl(value, location.href);
  state.feed = feed?.href || value;
  state.customFeed = state.feed !== DEFAULT_REGISTRY;
  state.feedBase = feed?.href || location.href;
  state.siteBase = "";
  state.plugins = [];
  state.status = "loading";
  $("feedLink").href = feed?.href || DEFAULT_REGISTRY;
  renderGallery();
  try {
    if (!feed) throw new Error("Invalid registry URL");
    const response = await fetch(feed, {
      signal,
      cache: "no-store",
      credentials: "omit",
      referrerPolicy: "no-referrer",
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (signal.aborted) return;
    if (data?.schema_version !== 1 || !Array.isArray(data.plugins))
      throw new Error("Invalid registry schema");
    const declaredRegistry = webUrl(data.registry_url, response.url);
    state.feedBase = response.url;
    state.siteBase = declaredRegistry ? new URL(".", declaredRegistry).href : "";
    const trustRank = (item) => (item.trust === "official" ? 0 : 1);
    state.plugins = data.plugins
      .map((entry) => parsePlugin(entry, response.url, state.siteBase))
      .sort((a, b) => trustRank(a) - trustRank(b));
    state.status = "";
  } catch (error) {
    if (signal.aborted) return;
    console.error("Failed to load plugin registry", error);
    state.status = "error";
  }
  renderGallery();
  syncDrawer();
}

function changeFeed(value) {
  const url = new URL(location.href);
  if (value === DEFAULT_REGISTRY) url.searchParams.delete("registry");
  else url.searchParams.set("registry", value);
  url.hash = "";
  history.replaceState(null, "", url);
  $("searchInput").value = "";
  state.category = "all";
  setSwitcher(false);
  $("sourceToggle").focus();
  loadRegistry(value);
}

function applyTheme({ rerender = true } = {}) {
  document.documentElement.dataset.theme = state.dark ? "dark" : "light";
  $("themeToggle").textContent = I18N[state.lang][state.dark ? "light" : "dark"];
  if (rerender && state.plugins.length) {
    renderGallery();
    if (drawer.open) syncDrawer();
  }
}

function applyLanguage() {
  const t = I18N[state.lang];
  document.documentElement.lang = state.lang === "zh" ? "zh-CN" : "en";
  document.title = "HerLive " + t.brand;
  $("langToggle").textContent = state.lang === "zh" ? "EN" : "中文";
  $("searchInput").placeholder = t.search;
  $("searchInput").setAttribute("aria-label", t.search);
  $("close").setAttribute("aria-label", t.close);
  $("lightboxClose").setAttribute("aria-label", t.close);
  document.querySelector(".tabs").setAttribute("aria-label", t.categories);
  for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = t[node.dataset.i18n];
  applyTheme({ rerender: false });
  renderGallery();
  if (drawer.open) syncDrawer();
}

$("langToggle").onclick = () => {
  state.lang = state.lang === "zh" ? "en" : "zh";
  applyLanguage();
};
$("themeToggle").onclick = () => {
  state.dark = !state.dark;
  applyTheme();
};
for (const tab of document.querySelectorAll(".tabs button")) {
  tab.onclick = () => {
    state.category = tab.dataset.i18n;
    renderGallery();
  };
}
$("searchInput").oninput = renderGallery;
$("sourceToggle").onclick = () => setSwitcher($("sourceForm").hidden);
$("sourceForm").onsubmit = (event) => {
  event.preventDefault();
  changeFeed($("registryInput").value.trim());
};
$("resetSource").onclick = () => changeFeed(DEFAULT_REGISTRY);
document.addEventListener("click", (event) => {
  if (!$("sourceForm").hidden && !event.target.closest("#sourceForm, #sourceToggle")) setSwitcher(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !$("sourceForm").hidden) {
    setSwitcher(false);
    $("sourceToggle").focus();
  }
});
$("copySkillPrompt").onclick = () => {
  const t = I18N[state.lang];
  copyText(t.prompt($("skill").href), t.copiedPrompt);
};
$("close").onclick = () => drawer.close();
$("lightboxClose").onclick = () => lightbox.close();
lightbox.onclick = (event) => {
  if (event.target === lightbox) lightbox.close();
};
lightbox.onclose = () => {
  $("lightboxImg").removeAttribute("src");
};
drawer.onclick = (event) => {
  if (event.target === drawer && event.clientX < drawer.getBoundingClientRect().left) drawer.close();
};
drawer.onclose = () => {
  cancelReadmeLoad();
  activeDrawerKey = "";
  if (lightbox.open) lightbox.close();
  $("toast").hidden = true;
  if (drawer.open || !location.hash) return;
  if (history.state?.fromGallery) history.back();
  else history.replaceState(null, "", location.pathname + location.search);
};
window.addEventListener("hashchange", syncDrawer);
const syncScrollHeader = () => document.body.classList.toggle("scrolled", window.scrollY > 4);
window.addEventListener("scroll", syncScrollHeader, { passive: true });
syncScrollHeader();
applyLanguage();
loadRegistry(state.feed);
