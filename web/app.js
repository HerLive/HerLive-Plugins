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
  "ui:activity_tray": {
    risk: "low",
    zh: "在顶栏与悬浮橱窗展示后台会话进度及审批",
    en: "Show live background activity pills and quick-reply popovers in the header and floating dock",
  },
  "network:outbound": {
    risk: "high",
    zh: "允许插件进程向外部网络发送请求",
    en: "Send network requests from the plugin process",
  },
};

const HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/;
const MAX_README_CHARS = 131_072;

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
  switch (slot) {
    case "skin":
    case "pointer":
    case "surface":
    case "provider":
    case "hook":
    case "personalization":
    case "ui":
    case "tool_pack":
      return slot;
    case "pointer_packs":
      return "pointer";
    case "perception":
      return "surface";
    case "hooks":
      return "hook";
    case "ui_actions":
      return "ui";
    case "tools":
    case "external_tools":
      return "tool_pack";
    default:
      return null;
  }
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

function createOfficialBadge(label) {
  const badge = element("span", "", "official-badge");
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "official-badge-icon");
  svg.setAttribute("width", "12");
  svg.setAttribute("height", "12");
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
  badge.append(svg, element("span", label));
  return badge;
}

function fallbackSvg(art) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 240 120");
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
    img.onerror = () => cover.replaceChildren(fallbackSvg(plugin.art));
    cover.append(img);
    return cover;
  }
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
    const caption = element("span", "", "caption");
    const meta = element("span", "", "caption-meta");
    meta.append(element("span", t[plugin.category], "cat-tag"));
    if (plugin.trust === "official" && !state.customFeed) {
      meta.append(createOfficialBadge(t.official));
    } else if (plugin.trust === "verified" && !state.customFeed) {
      meta.append(element("span", t.verified, "trust-tag"));
    }
    caption.append(element("strong", name), meta, element("span", t.view, "view"));
    card.append(artwork(plugin), caption);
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

function createMarkdownImageFigure(alt, rawSrc, title, baseUrl) {
  const safeSrc = resolveMarkdownAsset(rawSrc, baseUrl);
  if (!safeSrc) return null;
  const t = I18N[state.lang];
  const caption = (title || alt || "").trim();
  const figure = element("figure", "", "md-figure");
  const button = element("button", "", "md-img-btn");
  button.type = "button";
  button.setAttribute("aria-label", caption ? `${caption} — ${t.zoomPreview}` : t.zoomPreview);
  const img = document.createElement("img");
  img.src = safeSrc;
  img.alt = alt || "";
  img.loading = "lazy";
  img.decoding = "async";
  img.referrerPolicy = "no-referrer";
  img.onerror = () => figure.remove();
  button.onclick = () => openLightbox(safeSrc, caption);
  button.append(img);
  figure.append(button);
  if (caption) figure.append(element("figcaption", caption));
  return figure;
}

function parseLinkTarget(text, openParenIdx) {
  if (text[openParenIdx] !== "(") return null;
  let idx = openParenIdx + 1;
  while (idx < text.length && text[idx] === " ") idx++;
  let target = "";
  if (text[idx] === "<") {
    const closeAngle = text.indexOf(">", idx + 1);
    if (closeAngle === -1) return null;
    target = text.slice(idx + 1, closeAngle).trim();
    idx = closeAngle + 1;
  } else {
    let depth = 0;
    const start = idx;
    while (idx < text.length) {
      const ch = text[idx];
      if (ch === "\\" && idx + 1 < text.length) {
        idx += 2;
        continue;
      }
      if (ch === "(") depth++;
      else if (ch === ")") {
        if (depth === 0) break;
        depth--;
      } else if (/\s/.test(ch) && depth === 0) {
        break;
      }
      idx++;
    }
    target = text.slice(start, idx).trim();
  }
  while (idx < text.length && text[idx] === " ") idx++;
  let title = "";
  if (text[idx] === '"' || text[idx] === "'") {
    const quote = text[idx];
    const closeQuote = text.indexOf(quote, idx + 1);
    if (closeQuote === -1) return null;
    title = text.slice(idx + 1, closeQuote);
    idx = closeQuote + 1;
    while (idx < text.length && text[idx] === " ") idx++;
  }
  if (text[idx] !== ")") return null;
  return { target, title, endIdx: idx + 1 };
}

function findMatchingBracket(text, openIdx) {
  let depth = 0;
  for (let i = openIdx; i < text.length; i++) {
    const ch = text[i];
    if (ch === "\\" && i + 1 < text.length) {
      i++;
      continue;
    }
    if (ch === "`") {
      let ticks = 1;
      while (text[i + ticks] === "`") ticks++;
      const close = text.indexOf("`".repeat(ticks), i + ticks);
      if (close !== -1) {
        i = close + ticks - 1;
        continue;
      }
    }
    if (ch === "[") depth++;
    else if (ch === "]") {
      depth--;
      if (depth === 0) return i;
    }
  }
  return -1;
}

function isWordChar(ch) {
  return Boolean(ch && /[A-Za-z0-9]/.test(ch));
}

function findDelimClose(text, startIdx, delim, wordBoundary) {
  for (let i = startIdx; i <= text.length - delim.length; i++) {
    if (text[i] === "\\" && i + 1 < text.length) {
      i++;
      continue;
    }
    if (text[i] === "`") {
      let ticks = 1;
      while (text[i + ticks] === "`") ticks++;
      const close = text.indexOf("`".repeat(ticks), i + ticks);
      if (close !== -1) {
        i = close + ticks - 1;
        continue;
      }
    }
    if (text.startsWith(delim, i) && !/\s/.test(text[i - 1] || "")) {
      if (wordBoundary && isWordChar(text[i + delim.length])) continue;
      return i;
    }
  }
  return -1;
}

function appendInline(parent, text, ctx, allowLinks = true) {
  let buf = "";
  const flush = () => {
    if (!buf) return;
    parent.append(document.createTextNode(buf));
    buf = "";
  };

  let i = 0;
  while (i < text.length) {
    const ch = text[i];
    if (ch === "\\" && i + 1 < text.length && /[\\`*_{}[\]()#+\-.!|]/.test(text[i + 1])) {
      buf += text[i + 1];
      i += 2;
      continue;
    }
    if (ch === "`") {
      let ticks = 1;
      while (text[i + ticks] === "`") ticks++;
      const close = text.indexOf("`".repeat(ticks), i + ticks);
      if (close !== -1) {
        flush();
        let snippet = text.slice(i + ticks, close);
        if (snippet.length >= 2 && snippet.startsWith(" ") && snippet.endsWith(" ") && snippet.trim()) {
          snippet = snippet.slice(1, -1);
        }
        parent.append(element("code", snippet));
        i = close + ticks;
        continue;
      }
    }
    if (ch === "!" && text[i + 1] === "[") {
      const closeBracket = findMatchingBracket(text, i + 1);
      if (closeBracket !== -1 && text[closeBracket + 1] === "(") {
        const parsed = parseLinkTarget(text, closeBracket + 1);
        if (parsed) {
          const alt = text.slice(i + 2, closeBracket);
          const safeSrc = resolveMarkdownAsset(parsed.target, ctx.baseUrl);
          flush();
          if (safeSrc) {
            const t = I18N[state.lang];
            const caption = (parsed.title || alt || "").trim();
            const btn = element("button", "", "md-inline-img-btn");
            btn.type = "button";
            btn.setAttribute("aria-label", caption ? `${caption} — ${t.zoomPreview}` : t.zoomPreview);
            const img = document.createElement("img");
            img.src = safeSrc;
            img.alt = alt;
            img.loading = "lazy";
            img.decoding = "async";
            img.referrerPolicy = "no-referrer";
            btn.onclick = () => openLightbox(safeSrc, caption);
            btn.append(img);
            parent.append(btn);
          } else if (alt) {
            parent.append(document.createTextNode(alt));
          }
          i = parsed.endIdx;
          continue;
        }
      }
    }
    if (ch === "[" && allowLinks) {
      const closeBracket = findMatchingBracket(text, i);
      if (closeBracket !== -1 && text[closeBracket + 1] === "(") {
        const parsed = parseLinkTarget(text, closeBracket + 1);
        if (parsed) {
          const label = text.slice(i + 1, closeBracket);
          const safeHref = webUrl(parsed.target, ctx.baseUrl)?.href;
          flush();
          if (safeHref) {
            const anchor = document.createElement("a");
            anchor.href = safeHref;
            anchor.target = "_blank";
            anchor.rel = "noopener noreferrer";
            if (parsed.title) anchor.title = parsed.title;
            appendInline(anchor, label, ctx, false);
            parent.append(anchor);
          } else {
            appendInline(parent, label, ctx, false);
          }
          i = parsed.endIdx;
          continue;
        }
      }
    }
    if (text.startsWith("***", i) && !/\s/.test(text[i + 3] || "")) {
      const close = findDelimClose(text, i + 3, "***", false);
      if (close !== -1) {
        flush();
        const strong = document.createElement("strong");
        const em = document.createElement("em");
        appendInline(em, text.slice(i + 3, close), ctx, allowLinks);
        strong.append(em);
        parent.append(strong);
        i = close + 3;
        continue;
      }
    }
    if ((text.startsWith("**", i) || text.startsWith("__", i)) && !/\s/.test(text[i + 2] || "")) {
      const delim = text.slice(i, i + 2);
      const boundary = delim === "__";
      if (!boundary || !isWordChar(text[i - 1])) {
        const close = findDelimClose(text, i + 2, delim, boundary);
        if (close !== -1) {
          flush();
          const strong = document.createElement("strong");
          appendInline(strong, text.slice(i + 2, close), ctx, allowLinks);
          parent.append(strong);
          i = close + 2;
          continue;
        }
      }
    }
    if (text.startsWith("~~", i) && !/\s/.test(text[i + 2] || "")) {
      const close = findDelimClose(text, i + 2, "~~", false);
      if (close !== -1) {
        flush();
        const del = document.createElement("del");
        appendInline(del, text.slice(i + 2, close), ctx, allowLinks);
        parent.append(del);
        i = close + 2;
        continue;
      }
    }
    if ((ch === "*" || ch === "_") && !/\s/.test(text[i + 1] || "")) {
      const boundary = ch === "_";
      if (!boundary || !isWordChar(text[i - 1])) {
        const close = findDelimClose(text, i + 1, ch, boundary);
        if (close !== -1) {
          flush();
          const em = document.createElement("em");
          appendInline(em, text.slice(i + 1, close), ctx, allowLinks);
          parent.append(em);
          i = close + 1;
          continue;
        }
      }
    }
    buf += ch;
    i++;
  }
  flush();
}

function splitTableRow(line) {
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|") && !trimmed.endsWith("\\|")) trimmed = trimmed.slice(0, -1);
  const cells = [];
  let cur = "";
  let inCode = 0;
  for (let i = 0; i < trimmed.length; i++) {
    const ch = trimmed[i];
    if (ch === "\\" && trimmed[i + 1] === "|") {
      cur += "|";
      i++;
      continue;
    }
    if (ch === "`") {
      let ticks = 1;
      while (trimmed[i + ticks] === "`") ticks++;
      if (!inCode) inCode = ticks;
      else if (inCode === ticks) inCode = 0;
      cur += "`".repeat(ticks);
      i += ticks - 1;
      continue;
    }
    if (ch === "|" && !inCode) {
      cells.push(cur.trim());
      cur = "";
      continue;
    }
    cur += ch;
  }
  cells.push(cur.trim());
  return cells;
}

const TABLE_SEP_RE = /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$/;
const FENCE_RE = /^(\s*)(`{3,}|~{3,})(.*)$/;
const HEADING_RE = /^(#{1,6})\s+(.+?)\s*#*$/;
const HR_RE = /^\s*(?:-\s*){3,}$|^\s*(?:\*\s*){3,}$|^\s*(?:_\s*){3,}$/;
const LIST_ITEM_RE = /^(\s*)(?:([-*+])|(\d+)[.)])\s+(.*)$/;
const STANDALONE_IMG_RE =
  /^\s*!\[([^\]]*)\]\((<[^>]+>|[^)\s]+)(?:\s+(?:"([^"]*)"|'([^']*)'))?\)\s*$/;

function isTableStart(lines, idx) {
  if (idx + 1 >= lines.length) return false;
  if (!lines[idx].includes("|")) return false;
  const sep = lines[idx + 1];
  if (!sep.includes("|") && !sep.trim().startsWith("-")) return false;
  if (!TABLE_SEP_RE.test(sep)) return false;
  return splitTableRow(sep).length >= 1;
}

function renderMarkdownBlocks(lines, ctx, { skipLeadingH1 = false } = {}) {
  const frag = document.createDocumentFragment();
  let seenBlock = false;
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
      continue;
    }

    const fenceMatch = FENCE_RE.exec(line);
    if (fenceMatch) {
      const marker = fenceMatch[2];
      const fenceChar = marker[0];
      const fenceLen = marker.length;
      const lang = fenceMatch[3].trim().split(/\s+/)[0] || "";
      const codeLines = [];
      i++;
      while (i < lines.length) {
        const closeMatch = FENCE_RE.exec(lines[i]);
        if (
          closeMatch &&
          closeMatch[2][0] === fenceChar &&
          closeMatch[2].length >= fenceLen &&
          !closeMatch[3].trim()
        ) {
          i++;
          break;
        }
        codeLines.push(lines[i]);
        i++;
      }
      const pre = element("pre", "", "md-pre");
      const code = element("code", codeLines.join("\n"));
      if (/^[a-zA-Z0-9_+-]{1,24}$/.test(lang)) code.dataset.lang = lang.toLowerCase();
      pre.append(code);
      frag.append(pre);
      seenBlock = true;
      continue;
    }

    const headingMatch = HEADING_RE.exec(line.trim());
    if (headingMatch) {
      const level = headingMatch[1].length;
      i++;
      if (skipLeadingH1 && !seenBlock && level === 1) {
        seenBlock = true;
        continue;
      }
      const tag = "h" + Math.min(6, Math.max(3, level + 1));
      const heading = document.createElement(tag);
      appendInline(heading, headingMatch[2], ctx);
      frag.append(heading);
      seenBlock = true;
      continue;
    }

    if (HR_RE.test(line)) {
      frag.append(element("hr", "", "md-hr"));
      i++;
      seenBlock = true;
      continue;
    }

    const imgMatch = STANDALONE_IMG_RE.exec(line);
    if (imgMatch) {
      const rawTarget =
        imgMatch[2].startsWith("<") && imgMatch[2].endsWith(">")
          ? imgMatch[2].slice(1, -1)
          : imgMatch[2];
      const figure = createMarkdownImageFigure(
        imgMatch[1],
        rawTarget,
        imgMatch[3] ?? imgMatch[4] ?? "",
        ctx.baseUrl,
      );
      if (figure) frag.append(figure);
      i++;
      seenBlock = true;
      continue;
    }

    if (/^\s*>\s?/.test(line)) {
      const quoteLines = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        quoteLines.push(lines[i].replace(/^\s*>\s?/, ""));
        i++;
      }
      const quote = document.createElement("blockquote");
      quote.append(renderMarkdownBlocks(quoteLines, ctx));
      frag.append(quote);
      seenBlock = true;
      continue;
    }

    if (isTableStart(lines, i)) {
      const headers = splitTableRow(lines[i]);
      const aligns = splitTableRow(lines[i + 1]).map((cell) => {
        const clean = cell.trim();
        if (clean.startsWith(":") && clean.endsWith(":")) return "center";
        if (clean.endsWith(":")) return "right";
        return "";
      });
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        if (FENCE_RE.test(lines[i]) || HEADING_RE.test(lines[i].trim())) break;
        bodyRows.push(splitTableRow(lines[i]));
        i++;
      }
      const wrap = element("div", "", "md-table-wrap");
      const table = element("table", "", "md-table");
      const thead = document.createElement("thead");
      const headRow = document.createElement("tr");
      headers.forEach((cell, colIdx) => {
        const th = document.createElement("th");
        if (aligns[colIdx]) th.style.textAlign = aligns[colIdx];
        appendInline(th, cell, ctx);
        headRow.append(th);
      });
      thead.append(headRow);
      table.append(thead);
      if (bodyRows.length) {
        const tbody = document.createElement("tbody");
        for (const cells of bodyRows) {
          const tr = document.createElement("tr");
          for (let colIdx = 0; colIdx < headers.length; colIdx++) {
            const td = document.createElement("td");
            if (aligns[colIdx]) td.style.textAlign = aligns[colIdx];
            appendInline(td, cells[colIdx] || "", ctx);
            tr.append(td);
          }
          tbody.append(tr);
        }
        table.append(tbody);
      }
      wrap.append(table);
      frag.append(wrap);
      seenBlock = true;
      continue;
    }

    const listMatch = LIST_ITEM_RE.exec(line);
    if (listMatch) {
      const baseIndent = listMatch[1].length;
      const ordered = Boolean(listMatch[3]);
      const list = document.createElement(ordered ? "ol" : "ul");
      if (ordered && Number(listMatch[3]) > 1) list.start = Number(listMatch[3]);
      while (i < lines.length) {
        const curMatch = LIST_ITEM_RE.exec(lines[i]);
        if (!curMatch || curMatch[1].length !== baseIndent || Boolean(curMatch[3]) !== ordered) {
          break;
        }
        const itemLines = [curMatch[4]];
        const minChildIndent = baseIndent + 2;
        const contentIndent = baseIndent + (ordered ? curMatch[3].length + 2 : 2);
        i++;
        while (i < lines.length) {
          const next = lines[i];
          if (!next.trim()) {
            let look = i + 1;
            while (look < lines.length && !lines[look].trim()) look++;
            if (look >= lines.length) {
              i = look;
              break;
            }
            const afterBlank = lines[look];
            const nextIndent = afterBlank.match(/^(\s*)/)[1].length;
            const nextItem = LIST_ITEM_RE.exec(afterBlank);
            if (nextItem && nextItem[1].length === baseIndent && Boolean(nextItem[3]) === ordered) {
              i = look;
              break;
            }
            if (nextIndent >= minChildIndent) {
              itemLines.push("");
              i++;
              continue;
            }
            break;
          }
          const nextIndent = next.match(/^(\s*)/)[1].length;
          const nextItem = LIST_ITEM_RE.exec(next);
          if (nextItem && nextItem[1].length <= baseIndent) break;
          if (nextIndent >= minChildIndent) {
            itemLines.push(next.slice(Math.min(nextIndent, contentIndent)));
            i++;
          } else {
            break;
          }
        }
        const li = document.createElement("li");
        const hasChildBlocks = itemLines
          .slice(1)
          .some((itemLine) => !itemLine.trim() || FENCE_RE.test(itemLine) || LIST_ITEM_RE.test(itemLine));
        if (hasChildBlocks) {
          li.append(renderMarkdownBlocks(itemLines, ctx));
        } else {
          let text = itemLines.join(" ").trim();
          const taskMatch = /^\[([ xX])\]\s+(.*)$/.exec(text);
          if (taskMatch) {
            const done = taskMatch[1].toLowerCase() === "x";
            li.classList.add("md-task");
            li.append(element("span", done ? "✓" : "", "md-check" + (done ? " done" : "")));
            text = taskMatch[2];
          }
          appendInline(li, text, ctx);
        }
        list.append(li);
      }
      frag.append(list);
      seenBlock = true;
      continue;
    }

    const paraLines = [];
    while (i < lines.length && lines[i].trim()) {
      if (
        paraLines.length &&
        (FENCE_RE.test(lines[i]) ||
          HEADING_RE.test(lines[i].trim()) ||
          HR_RE.test(lines[i]) ||
          /^\s*>\s?/.test(lines[i]) ||
          LIST_ITEM_RE.test(lines[i]) ||
          STANDALONE_IMG_RE.test(lines[i]) ||
          isTableStart(lines, i))
      ) {
        break;
      }
      paraLines.push(lines[i].trim());
      i++;
    }
    const p = document.createElement("p");
    appendInline(p, paraLines.join(" "), ctx);
    frag.append(p);
    seenBlock = true;
  }

  return frag;
}

function renderMarkdown(markdown, baseUrl) {
  const clean = markdown.slice(0, MAX_README_CHARS).replace(/\r\n?/g, "\n");
  return renderMarkdownBlocks(clean.split("\n"), { baseUrl }, { skipLeadingH1: true });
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
    content.replaceChildren(renderMarkdown(cached.text, cached.baseUrl));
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
    content.replaceChildren(renderMarkdown(text, baseUrl));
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

function applyTheme() {
  document.documentElement.dataset.theme = state.dark ? "dark" : "light";
  $("themeToggle").textContent = I18N[state.lang][state.dark ? "light" : "dark"];
  if (state.plugins.length) {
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
