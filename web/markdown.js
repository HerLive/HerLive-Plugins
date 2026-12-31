const MAX_README_CHARS = 131_072;

const TABLE_SEP_RE = /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$/;
const FENCE_RE = /^(\s*)(`{3,}|~{3,})(.*)$/;
const HEADING_RE = /^(#{1,6})\s+(.+?)\s*#*$/;
const HR_RE = /^\s*(?:-\s*){3,}$|^\s*(?:\*\s*){3,}$|^\s*(?:_\s*){3,}$/;
const LIST_ITEM_RE = /^(\s*)(?:([-*+])|(\d+)[.)])\s+(.*)$/;
const STANDALONE_IMG_RE =
  /^\s*!\[([^\]]*)\]\((<[^>]+>|[^)\s]+)(?:\s+(?:"([^"]*)"|'([^']*)'))?\)\s*$/;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function createImageButton(src, alt, caption, className, ctx, onError) {
  const button = element("button", "", className);
  button.type = "button";
  button.setAttribute("aria-label", caption ? `${caption} — ${ctx.zoomLabel}` : ctx.zoomLabel);
  const img = document.createElement("img");
  img.src = src;
  img.alt = alt || "";
  img.loading = "lazy";
  img.decoding = "async";
  img.referrerPolicy = "no-referrer";
  if (onError) img.onerror = onError;
  button.onclick = () => ctx.onOpenImage(src, caption);
  button.append(img);
  return button;
}

function createImageFigure(alt, rawSrc, title, ctx) {
  const safeSrc = ctx.resolveAsset(rawSrc, ctx.baseUrl);
  if (!safeSrc) return null;
  const caption = (title || alt || "").trim();
  const figure = element("figure", "", "md-figure");
  figure.append(createImageButton(safeSrc, alt, caption, "md-img-btn", ctx, () => figure.remove()));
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
          const safeSrc = ctx.resolveAsset(parsed.target, ctx.baseUrl);
          flush();
          if (safeSrc) {
            const caption = (parsed.title || alt || "").trim();
            parent.append(createImageButton(safeSrc, alt, caption, "md-inline-img-btn", ctx));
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
          const safeHref = ctx.resolveLink(parsed.target, ctx.baseUrl);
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

function isTableStart(lines, idx) {
  if (idx + 1 >= lines.length || !lines[idx].includes("|")) return false;
  const sep = lines[idx + 1];
  if (!sep.includes("|") && !sep.trim().startsWith("-")) return false;
  return TABLE_SEP_RE.test(sep) && splitTableRow(sep).length >= 1;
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
      const heading = document.createElement("h" + Math.min(6, Math.max(3, level + 1)));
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
      const figure = createImageFigure(imgMatch[1], rawTarget, imgMatch[3] ?? imgMatch[4] ?? "", ctx);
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

export function renderMarkdown(markdown, ctx) {
  const clean = markdown.slice(0, MAX_README_CHARS).replace(/\r\n?/g, "\n");
  return renderMarkdownBlocks(clean.split("\n"), ctx, { skipLeadingH1: true });
}
