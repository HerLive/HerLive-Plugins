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
    appearance: "外观",
    productivity: "效率",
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
    audit: "权限清单",
    none: "未声明权限",
    unknown: "未知权限，请向作者核实用途。",
    risk: { low: "低风险", medium: "中风险", high: "高风险" },
    missing: "未提供",
    install: "复制安装链接",
    cli: "复制 CLI 命令",
    download: "下载 .zip",
    copiedUrl: "已复制安装链接，可粘贴到 HerLive 的插件设置中",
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
    appearance: "Appearance",
    productivity: "Productivity",
    devices: "Devices",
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
    audit: "Permissions",
    none: "No permissions declared",
    unknown: "Unknown permission. Check with the author before installing.",
    risk: { low: "Low", medium: "Medium", high: "High" },
    missing: "Unavailable",
    install: "Copy Install URL",
    cli: "Copy CLI Command",
    download: "Download .zip",
    copiedUrl: "Install URL copied. Paste it into HerLive’s plugin settings.",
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
    risk: "medium",
    zh: "读取隐去敏感信息的会话操作记录",
    en: "Read session activity with sensitive details removed",
  },
  "context:screen": {
    risk: "high",
    zh: "按需读取屏幕画面，密码和隐私窗口除外",
    en: "Request screen images, excluding password and private windows",
  },
  "context:debug_surface": {
    risk: "medium",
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
    risk: "medium",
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
  "network:outbound": {
    risk: "high",
    zh: "允许插件进程向外部网络发送请求",
    en: "Send network requests from the plugin process",
  },
};

const FEATURED = new Map([
  [
    "herlive.amber-atelier-skin",
    {
      art: "amber",
      category: "appearance",
      name: "琥珀工坊",
      description: "以温润的纸白和深琥珀色为工作区配色，提供浅色和深色两套主题。",
    },
  ],
  [
    "herlive.task-radar-assistant",
    {
      art: "radar",
      category: "productivity",
      name: "任务雷达",
      description:
        "在侧栏跟进会话里的待办。这个示例整合了个性化指令、异步工具、操作审核和事件监听，支持声明式面板和嵌入式网页两种界面。",
    },
  ],
  [
    "herlive.echo-remote-surface",
    {
      art: "remote",
      category: "devices",
      name: "远程桌面",
      description:
        "用于接入远程虚拟机、浏览器或移动设备的 JSON-RPC 2.0 示例。可用任意语言实现，预览画面在内存中模拟生成。",
    },
  ],
]);

const state = {
  lang: navigator.language.toLowerCase().startsWith("zh") ? "zh" : "en",
  dark: matchMedia("(prefers-color-scheme: dark)").matches,
  category: "all",
  feed: new URLSearchParams(location.search).get("registry") || DEFAULT_REGISTRY,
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

function parsePlugin(entry, base) {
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

  // A custom feed can reuse an official ID. Keep its identity and copy separate.
  const officialFeed = state.feed === DEFAULT_REGISTRY;
  const featured = officialFeed ? FEATURED.get(id) : undefined;
  const trust = officialFeed && ["official", "verified"].includes(entry.trust) ? entry.trust : "external";
  let category = "tools";
  let art = "layers";
  if (slots.includes("skin")) {
    category = "appearance";
    art = "cursor";
  } else if (slots.includes("surface") || slots.includes("perception")) {
    category = "devices";
    art = "remote";
  } else if (slots.includes("personalization") || slots.includes("ui")) {
    category = "productivity";
    art = "messages";
  }
  const source = webUrl(entry.source_url, base);
  const archive = webUrl(entry.archive_url, base);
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
    digest: entry.sha256,
    featured,
    category: featured?.category || category,
    art: featured?.art || art,
  };
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function artwork(art) {
  const cover = element("span", "", `art ${art}`);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 240 120");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(svg.namespaceURI, "use");
  use.setAttribute("href", "#" + art);
  svg.append(use);
  cover.append(svg);
  return cover;
}

function localized(plugin) {
  return state.lang === "zh" && plugin.featured ? plugin.featured : plugin;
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
  const custom = state.feed !== DEFAULT_REGISTRY;
  $("feedInfo").hidden = !custom;
  $("feedInfo").textContent = custom ? `${t.custom} · ${webUrl(state.feed)?.host || "—"}` : "";
  const query = $("searchInput").value.trim().toLowerCase();
  for (const plugin of state.plugins) {
    if (state.category !== "all" && state.category !== plugin.category) continue;
    const { name, description } = localized(plugin);
    const terms = [
      plugin.id,
      plugin.name,
      name,
      plugin.description,
      description,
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
    const caption = element("span", "", "caption");
    caption.append(
      element("strong", name),
      element("small", `${t[plugin.category]} • ${t[plugin.trust]}`),
      element("span", t.view, "view"),
    );
    card.append(artwork(plugin.art), caption);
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
let toastTimer;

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
    if (drawer.open) drawer.close();
    return;
  }
  const t = I18N[state.lang];
  const { name, description } = localized(plugin);
  const { archive, source, digest } = plugin;
  $("drawerHeading").textContent = state.feed === DEFAULT_REGISTRY ? t.details : $("feedInfo").textContent;
  $("preview").replaceChildren(artwork(plugin.art));
  $("pluginName").textContent = name;
  $("description").textContent = description;
  $("author").textContent = `${plugin.author || t.community} · v${plugin.version}`;
  $("source").hidden = !source;
  $("source").textContent = (source?.hostname === "github.com" ? "GitHub " : "") + t.source;
  if (source) $("source").href = source.href;
  else $("source").removeAttribute("href");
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
  if (!drawer.open) drawer.showModal();
  drawer.scrollTop = 0;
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
  const { signal } = pending;
  const feed = webUrl(value, location.href);
  state.feed = feed?.href || value;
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
    const featuredOrder = [...FEATURED.keys()];
    const rank = (item) => (item.featured ? featuredOrder.indexOf(item.id) : featuredOrder.length);
    state.plugins = data.plugins
      .map((entry) => parsePlugin(entry, response.url))
      .sort((a, b) => rank(a) - rank(b));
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

function applyTheme() {
  document.documentElement.dataset.theme = state.dark ? "dark" : "light";
  $("themeToggle").textContent = I18N[state.lang][state.dark ? "light" : "dark"];
}

function applyLanguage() {
  const t = I18N[state.lang];
  document.documentElement.lang = state.lang === "zh" ? "zh-CN" : "en";
  document.title = "HerLive " + t.brand;
  $("langToggle").textContent = state.lang === "zh" ? "EN" : "中文";
  $("searchInput").placeholder = t.search;
  $("searchInput").setAttribute("aria-label", t.search);
  $("close").setAttribute("aria-label", t.close);
  document.querySelector(".tabs").setAttribute("aria-label", t.categories);
  for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = t[node.dataset.i18n];
  applyTheme();
  renderGallery();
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
drawer.onclick = (event) => {
  if (event.target === drawer && event.clientX < drawer.getBoundingClientRect().left) drawer.close();
};
drawer.onclose = () => {
  $("toast").hidden = true;
  if (drawer.open || !location.hash) return;
  if (history.state?.fromGallery) history.back();
  else history.replaceState(null, "", location.pathname + location.search);
};
window.addEventListener("hashchange", syncDrawer);
applyLanguage();
loadRegistry(state.feed);
