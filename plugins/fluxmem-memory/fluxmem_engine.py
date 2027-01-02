"""FluxMem three-tier adaptive memory engine (STIM -> MTEM -> LTSM) with BMM gating.

Implements the core mechanisms of FluxMem ("Choosing How to Remember: Adaptive Memory
Structures for LLM Agents") in a zero-daemon local SQLite WAL + vector/BM25 hybrid store,
with optional OpenAI-compatible remote embedding and sub-topic extraction hooks.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

LOCAL_EMBED_DIM = 192
_EPS = 1e-4
_MAX_EMBED_RESPONSE_BYTES = 2 * 1024 * 1024
_MAX_SNAPSHOT_JSON_BYTES = 180 * 1024
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_APP_TITLE_SPLIT_RE = re.compile(r"\s*(?:·|—|\s-\s|\s\|\s)\s*")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")

_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./:-]*|[\u4e00-\u9fff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{1,31}")
_CAMEL_TECH_RE = re.compile(
    r"\b(?:[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+|[A-Z]{2,}[0-9]*|[a-z]+[-_][a-z0-9_-]+)\b"
)
_CJK_SPAN_RE = re.compile(r"[\u4e00-\u9fff]{2,14}")
_QUOTED_ENTITY_RE = re.compile(r"[「『“\"'`《]([^」』”\"'`》]{2,24})[」』”\"'`》]")

_RELATION_MARKERS = (
    "属于",
    "依赖",
    "连接",
    "关联",
    "负责",
    "对接",
    "部署在",
    "迁移到",
    "切换",
    "对比",
    "区别",
    "belongs to",
    "depends on",
    "connected",
    "related",
    "deployed on",
    "migrated",
    "compared",
    "versus",
)
_SEQUENTIAL_MARKERS = (
    "第一步",
    "第二步",
    "首先",
    "然后",
    "接着",
    "最后",
    "报错",
    "修复",
    "重启",
    "编译",
    "打包",
    "first",
    "then",
    "next",
    "finally",
    "step 1",
    "step 2",
    "build",
    "deploy",
)
_HIERARCHY_MARKERS = (
    "一方面",
    "另一方面",
    "分为",
    "包括",
    "模块",
    "方案一",
    "方案二",
    "总结",
    "架构",
    "维度",
    "overview",
    "category",
    "option 1",
    "option 2",
    "architecture",
    "breakdown",
)

# Explicit durable-memory cues spoken by users in Chinese or English.
_EXPLICIT_REMEMBER_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "workflow",
        "workflow_rule",
        re.compile(
            r"(?:记住|记一下|以后(?:每次|都)?|默认(?:都)?)\s*(?:在\s*([A-Za-z0-9\u4e00-\u9fff._-]{2,20})\s*(?:里|中|上))?[,，:：]?\s*(.{6,140})"
        ),
    ),
    (
        "profile",
        "user_preference",
        re.compile(
            r"(?:我(?:平时)?(?:习惯|喜欢|偏好|一般用|常用)|我不喜欢|不要给我)\s*(.{4,120})"
        ),
    ),
    (
        "fact",
        "project_fact",
        re.compile(
            r"(?:我们的?(?:项目|仓库|服务器|分支|网关|部署)(?:地址|名字|是|在|用的?是))\s*(.{4,120})"
        ),
    ),
)

_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "have",
        "will",
        "what",
        "when",
        "where",
        "which",
        "怎么",
        "什么",
        "一下",
        "一个",
        "这个",
        "那个",
        "我们",
        "你们",
        "可以",
        "现在",
        "然后",
        "帮我",
        "看看",
        "就是",
        "因为",
        "所以",
        "如果",
        "已经",
    }
)


def now_ms() -> int:
    return int(time.time() * 1000)


def _gen_id(prefix: str) -> str:
    seed = f"{prefix}:{time.time_ns()}:{secrets.token_hex(6)}".encode()
    return f"{prefix}_{hashlib.sha256(seed).hexdigest()[:12]}"


def extract_app_name(foreground: str | None) -> str:
    """Extract normalized application name from HerLive foreground titles (`App - Window`)."""
    clean = str(foreground or "").strip()
    if not clean:
        return ""
    head = _APP_TITLE_SPLIT_RE.split(clean, maxsplit=1)[0].strip()
    return head[:48]


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _validate_outbound_base_url(raw_url: str) -> str | None:
    """Allow only https:// or loopback http:// URLs without embedded credentials."""
    clean = raw_url.strip().rstrip("/")
    if not clean:
        return None
    parsed = urllib.parse.urlparse(clean)
    if parsed.username or parsed.password or not parsed.hostname:
        return None
    host = parsed.hostname.lower()
    if parsed.scheme == "https":
        return clean
    if parsed.scheme == "http" and host in _LOOPBACK_HOSTS:
        return clean
    return None


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP 30x redirects so Bearer API keys cannot leak or pivot to internal hosts."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise urllib.error.HTTPError(
            req.full_url, code, f"Redirects disabled for outbound embedding requests: {msg}",
            headers, fp,
        )


def tokenize_bilingual(text: str) -> list[str]:
    """Tokenize mixed CJK and Latin text into lowercase words and CJK unigrams + bigrams."""
    lower = text.lower()
    raw = _WORD_RE.findall(lower)
    tokens: list[str] = []
    cjk_run: list[str] = []
    for tok in raw:
        if len(tok) == 1 and "\u4e00" <= tok <= "\u9fff":
            cjk_run.append(tok)
            tokens.append(tok)
        else:
            if len(cjk_run) >= 2:
                for idx in range(len(cjk_run) - 1):
                    bg = cjk_run[idx] + cjk_run[idx + 1]
                    if bg not in _STOPWORDS:
                        tokens.append(bg)
            cjk_run.clear()
            if len(tok) >= 2 and tok not in _STOPWORDS:
                tokens.append(tok)
    if len(cjk_run) >= 2:
        for idx in range(len(cjk_run) - 1):
            bg = cjk_run[idx] + cjk_run[idx + 1]
            if bg not in _STOPWORDS:
                tokens.append(bg)
    return tokens


def extract_keywords_and_entities(
    text: str, foreground_app: str = ""
) -> tuple[list[str], list[str]]:
    """Extract salient technical/named entities and keywords without external NLP models."""
    entities: list[str] = []
    seen_ent: set[str] = set()

    def _add_ent(val: str) -> None:
        clean = val.strip(" ,.:;!?()[]{}'\"“”‘’")
        key = clean.lower()
        if len(clean) < 2 or key in _STOPWORDS or key in seen_ent:
            return
        seen_ent.add(key)
        entities.append(clean)

    if foreground_app:
        app_head = extract_app_name(foreground_app)
        if 2 <= len(app_head) <= 28:
            _add_ent(app_head)

    for m in _QUOTED_ENTITY_RE.finditer(text):
        _add_ent(m.group(1))
    for m in _CAMEL_TECH_RE.finditer(text):
        _add_ent(m.group(0))
    for m in _LATIN_WORD_RE.finditer(text):
        word = m.group(0)
        if word[0].isupper() or any(ch in word for ch in ("_", "-", ".", "/")):
            _add_ent(word)

    # Salient CJK compound noun candidates around technical/project contexts.
    for m in re.finditer(
        r"([\u4e00-\u9fff]{2,6}(?:插件|系统|仓库|分支|网关|模型|服务|引擎|词典|光标|配置|协议))",
        text,
    ):
        _add_ent(m.group(1))

    freq: dict[str, int] = defaultdict(int)
    for tok in tokenize_bilingual(text):
        if len(tok) >= 2 and tok not in _STOPWORDS:
            freq[tok] += 1
    ranked_kw = sorted(freq.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0]))
    keywords = [k for k, _ in ranked_kw[:14]]
    return keywords, entities[:12]


def local_semantic_embedding(text: str, dim: int = LOCAL_EMBED_DIM) -> list[float]:
    """Compute a deterministic L2-normalized signed feature-hashed semantic vector."""
    vec = [0.0] * dim
    tokens = tokenize_bilingual(text)
    if not tokens:
        return vec
    features: list[tuple[str, float]] = [(tok, 1.0) for tok in tokens]
    for idx in range(len(tokens) - 1):
        features.append((f"{tokens[idx]}_{tokens[idx + 1]}", 0.65))
    for tok in tokens:
        if len(tok) >= 4 and tok.isascii():
            for k in range(len(tok) - 2):
                features.append((f"#{tok[k : k + 3]}", 0.35))

    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode(), digest_size=8).digest()
        h_val = int.from_bytes(digest, "little")
        bucket = h_val % dim
        sign = 1.0 if ((h_val >> 32) & 1) == 0 else -1.0
        vec[bucket] += sign * weight

    norm_sq = sum(v * v for v in vec)
    if norm_sq <= 1e-12:
        return vec
    inv_norm = 1.0 / math.sqrt(norm_sq)
    return [round(v * inv_norm, 6) for v in vec]


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 1e-12 or norm_b <= 1e-12:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


def jaccard_similarity(items_a: list[str], items_b: list[str]) -> float:
    set_a = {s.lower() for s in items_a if s}
    set_b = {s.lower() for s in items_b if s}
    if not set_a or not set_b:
        return 0.0
    return len(set_a & set_b) / len(set_a | set_b)


# --- Beta Mixture Model (BMM) 2-Component Probabilistic Gate ---


def _clamp01(val: float) -> float:
    return max(_EPS, min(1.0 - _EPS, val))


def _log_beta_pdf(x: float, alpha: float, beta: float) -> float:
    log_norm = math.lgamma(alpha + beta) - math.lgamma(alpha) - math.lgamma(beta)
    return log_norm + (alpha - 1.0) * math.log(x) + (beta - 1.0) * math.log(1.0 - x)


def _weighted_beta_mom(xs: list[float], weights: list[float]) -> tuple[float, float]:
    w_sum = sum(weights)
    if w_sum <= 1e-9:
        return (2.0, 2.0)
    mean = _clamp01(sum(w * x for w, x in zip(weights, xs, strict=True)) / w_sum)
    var = sum(w * (x - mean) ** 2 for w, x in zip(weights, xs, strict=True)) / w_sum
    max_var = mean * (1.0 - mean) * 0.85
    # Floor variance and cap total concentration kappa = alpha + beta together so
    # single-point spikes never collapse component width or skew alpha/(alpha+beta).
    var = max(2.5e-3, min(var, max_var))
    kappa = max(2.2, min(16.0, (mean * (1.0 - mean) / var) - 1.0))
    alpha = max(0.45, mean * kappa)
    beta = max(0.45, (1.0 - mean) * kappa)
    return (alpha, beta)


def bmm_gate_posteriors(
    raw_scores: list[float],
    *,
    tau_bmm: float = 0.65,
    m_min: int = 1,
    min_raw_floor: float = 0.12,
    n_iter: int = 24,
) -> tuple[list[float], list[int]]:
    """Fit a 2-component Beta Mixture Model via EM and return (posteriors, accepted_indices).

    Replaces brittle fixed cosine thresholds with FluxMem's distribution-adaptive BMMGate.
    """
    n = len(raw_scores)
    if n == 0:
        return ([], [])
    if all(s < min_raw_floor for s in raw_scores):
        return ([0.0] * n, [])
    if n == 1:
        post = min(0.99, max(0.0, raw_scores[0]))
        accepted = [0] if raw_scores[0] >= min_raw_floor else []
        return ([round(post, 4)], accepted)

    lo = min(raw_scores)
    hi = max(raw_scores)
    if hi - lo < 1e-5:
        uniform_post = 0.82 if hi >= min_raw_floor * 1.5 else 0.35
        posts = [uniform_post] * n
        if uniform_post >= tau_bmm:
            return (posts, list(range(n)))
        best_idx = max(range(n), key=lambda idx: raw_scores[idx])
        return (posts, [best_idx] if m_min >= 1 and raw_scores[best_idx] >= min_raw_floor else [])

    # Anchor both floor (<= 0.0) and ceiling (>= 0.38) so weak distractor-only pools
    # stay in the low-similarity Beta component instead of stretching to 0.96.
    anchor_lo = min(0.0, lo)
    span = max(0.38, hi - anchor_lo)
    xs = [_clamp01(0.04 + 0.92 * ((s - anchor_lo) / span)) for s in raw_scores]

    # Component 0 = background noise (low mean), Component 1 = relevant signal (high mean).
    alpha0, beta0 = 1.4, 4.2
    alpha1, beta1 = 4.2, 1.4
    pi1 = 0.35
    resp1 = [1.0 if x >= 0.55 else 0.15 for x in xs]

    for _ in range(n_iter):
        # E-step
        for idx, x in enumerate(xs):
            lp0 = math.log(max(_EPS, 1.0 - pi1)) + _log_beta_pdf(x, alpha0, beta0)
            lp1 = math.log(max(_EPS, pi1)) + _log_beta_pdf(x, alpha1, beta1)
            m_lp = max(lp0, lp1)
            p0 = math.exp(lp0 - m_lp)
            p1 = math.exp(lp1 - m_lp)
            resp1[idx] = p1 / max(1e-12, p0 + p1)

        # M-step
        resp0 = [1.0 - r for r in resp1]
        pi1 = _clamp01(sum(resp1) / n)
        alpha0, beta0 = _weighted_beta_mom(xs, resp0)
        alpha1, beta1 = _weighted_beta_mom(xs, resp1)

        # Enforce ordering: component 1 always represents higher similarity mean.
        mean0 = alpha0 / (alpha0 + beta0)
        mean1 = alpha1 / (alpha1 + beta1)
        if mean1 < mean0:
            alpha0, alpha1 = alpha1, alpha0
            beta0, beta1 = beta1, beta0
            pi1 = 1.0 - pi1
            resp1 = [1.0 - r for r in resp1]

    posteriors = [round(r, 4) for r in resp1]
    accepted = [
        idx
        for idx, (post, raw) in enumerate(zip(posteriors, raw_scores, strict=True))
        if post >= tau_bmm and raw >= min_raw_floor
    ]
    if len(accepted) < m_min:
        ranked = sorted(range(n), key=lambda idx: raw_scores[idx], reverse=True)
        for idx in ranked:
            if raw_scores[idx] >= min_raw_floor and idx not in accepted:
                accepted.append(idx)
            if len(accepted) >= m_min:
                break
    accepted.sort(key=lambda idx: (posteriors[idx], raw_scores[idx]), reverse=True)
    return (posteriors, accepted)


# --- BM25 Scorer ---


def compute_bm25_scores(
    query_tokens: list[str],
    docs_tokens: list[list[str]],
    *,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[float]:
    n_docs = len(docs_tokens)
    if n_docs == 0 or not query_tokens:
        return [0.0] * n_docs
    df: dict[str, int] = defaultdict(int)
    for d_toks in docs_tokens:
        for tok in set(d_toks):
            df[tok] += 1
    avgdl = max(1.0, sum(len(d) for d in docs_tokens) / n_docs)
    q_unique = list(dict.fromkeys(query_tokens))
    has_compound = any(len(t) >= 2 for t in q_unique)

    scores: list[float] = []
    for d_toks in docs_tokens:
        dl = len(d_toks)
        if dl == 0:
            scores.append(0.0)
            continue
        tf_map: dict[str, int] = defaultdict(int)
        for tok in d_toks:
            tf_map[tok] += 1
        score = 0.0
        for q_tok in q_unique:
            freq = tf_map.get(q_tok, 0)
            if freq == 0:
                continue
            doc_freq = df.get(q_tok, 0)
            idf = math.log(1.0 + (n_docs - doc_freq + 0.5) / (doc_freq + 0.5))
            num = freq * (k1 + 1.0)
            den = freq + k1 * (1.0 - b + b * (dl / avgdl))
            tok_weight = 0.20 if (has_compound and len(q_tok) == 1) else 1.0
            score += tok_weight * idf * (num / den)
        scores.append(score)
    return scores


# --- Conversation-Aware Adaptive Memory Structure Selector ---


@dataclass(kw_only=True)
class StructureDecision:
    structure_type: str  # "linear" | "graph" | "hierarchy"
    reason: str
    features: dict[str, float]


def select_adaptive_structure(pages: list[dict[str, Any]]) -> StructureDecision:
    """Select 'linear', 'graph', or 'hierarchy' from interaction features (FluxMem §3.2)."""
    if not pages:
        return StructureDecision(structure_type="linear", reason="empty_default", features={})

    n_pages = len(pages)
    all_entities: set[str] = set()
    entity_mentions = 0
    total_tokens = 0
    rel_hits = 0
    seq_hits = 0
    hier_hits = 0
    topic_transitions = 0
    prev_kw: list[str] = []

    for page in pages:
        text = f"{page.get('user_input', '')} {page.get('agent_response', '')}"
        lower = text.lower()
        toks = tokenize_bilingual(text)
        total_tokens += max(1, len(toks))
        ents = page.get("entities") or []
        all_entities.update(e.lower() for e in ents)
        entity_mentions += len(ents)
        kw = page.get("keywords") or []
        if prev_kw and kw and jaccard_similarity(prev_kw, kw) < 0.16:
            topic_transitions += 1
        if kw:
            prev_kw = kw

        for marker in _RELATION_MARKERS:
            if marker in lower:
                rel_hits += 1
        for marker in _SEQUENTIAL_MARKERS:
            if marker in lower:
                seq_hits += 1
        for marker in _HIERARCHY_MARKERS:
            if marker in lower:
                hier_hits += 1

    entity_density = len(all_entities) / max(1.0, n_pages)
    topic_diversity = topic_transitions / max(1.0, n_pages - 1) if n_pages > 1 else 0.0

    graph_score = 0.45 * min(2.5, entity_density * 0.65) + 0.40 * min(2.0, rel_hits * 0.55)
    if len(all_entities) >= 4:
        graph_score += 0.45

    hier_score = (
        0.42 * topic_diversity
        + 0.48 * min(2.2, hier_hits * 0.60)
        - 0.22 * min(1.5, seq_hits * 0.40)
    )
    if n_pages >= 4 and topic_transitions >= 2 and seq_hits == 0:
        hier_score += 0.42

    linear_score = 0.48 + 0.42 * min(2.2, seq_hits * 0.48) - 0.15 * min(1.5, hier_hits * 0.50)

    features = {
        "page_count": float(n_pages),
        "unique_entities": float(len(all_entities)),
        "entity_density": round(entity_density, 3),
        "topic_diversity": round(topic_diversity, 3),
        "graph_score": round(graph_score, 3),
        "hierarchy_score": round(hier_score, 3),
        "linear_score": round(linear_score, 3),
    }

    if graph_score >= hier_score and graph_score > linear_score:
        return StructureDecision(
            structure_type="graph",
            reason=f"high entity/relational density ({len(all_entities)} entities, rel={rel_hits})",
            features=features,
        )
    if hier_score > linear_score:
        return StructureDecision(
            structure_type="hierarchy",
            reason=(
                f"multi-topic branching ({topic_transitions} transitions across {n_pages} pages)"
            ),
            features=features,
        )
    return StructureDecision(
        structure_type="linear",
        reason=f"sequential progression ({n_pages} continuous steps)",
        features=features,
    )


def build_structure_index(structure_type: str, pages: list[dict[str, Any]]) -> dict[str, Any]:
    """Construct structure-specific graph nodes/edges, hierarchy tree, or linear chain."""
    if structure_type == "graph":
        entity_pages: dict[str, list[str]] = defaultdict(list)
        entity_display: dict[str, str] = {}
        edge_weights: dict[tuple[str, str], int] = defaultdict(int)
        for page in pages:
            pid = str(page["page_id"])
            ents = list(dict.fromkeys(page.get("entities") or []))
            keys: list[str] = []
            for ent in ents:
                k = ent.lower()
                entity_display.setdefault(k, ent)
                if pid not in entity_pages[k]:
                    entity_pages[k].append(pid)
                keys.append(k)
            for idx in range(len(keys)):
                for jdx in range(idx + 1, len(keys)):
                    a, b = sorted((keys[idx], keys[jdx]))
                    edge_weights[(a, b)] += 1

        nodes: list[dict[str, Any]] = [
            {"id": k, "label": entity_display[k], "page_ids": pids, "degree": 0}
            for k, pids in entity_pages.items()
        ]
        deg_map: dict[str, int] = defaultdict(int)
        edges: list[dict[str, Any]] = []
        for (a, b), weight in sorted(edge_weights.items(), key=lambda kv: -kv[1])[:48]:
            deg_map[a] += 1
            deg_map[b] += 1
            edges.append(
                {
                    "source": entity_display[a],
                    "target": entity_display[b],
                    "source_id": a,
                    "target_id": b,
                    "weight": weight,
                }
            )
        for node in nodes:
            node["degree"] = deg_map[str(node["id"])]
        nodes.sort(key=lambda n: (-int(n["degree"]), -len(list(n["page_ids"])), str(n["label"])))
        return {"kind": "graph", "nodes": nodes[:24], "edges": edges}

    if structure_type == "hierarchy":
        branches: list[dict[str, Any]] = []
        for page in pages:
            pid = str(page["page_id"])
            p_kw = page.get("keywords") or []
            p_app = str(page.get("foreground_app") or "").strip()
            placed = False
            for branch in branches:
                overlap = jaccard_similarity(branch["keywords"], p_kw)
                same_app = bool(p_app and p_app == branch.get("app"))
                if overlap >= 0.20 or (same_app and overlap >= 0.10):
                    branch["page_ids"].append(pid)
                    for kw in p_kw:
                        if kw not in branch["keywords"] and len(branch["keywords"]) < 10:
                            branch["keywords"].append(kw)
                    placed = True
                    break
            if not placed:
                lead = p_app or (p_kw[0] if p_kw else "subtopic")
                sub_kw = ", ".join(p_kw[:3]) if p_kw else "general"
                branches.append(
                    {
                        "branch_id": f"b{len(branches) + 1}",
                        "label": f"{lead}: {sub_kw}",
                        "app": p_app,
                        "keywords": list(p_kw[:8]),
                        "page_ids": [pid],
                    }
                )
        return {"kind": "hierarchy", "branches": branches}

    chain = []
    for idx, page in enumerate(pages):
        chain.append(
            {
                "step": idx + 1,
                "page_id": page["page_id"],
                "prev_page_id": pages[idx - 1]["page_id"] if idx > 0 else None,
                "next_page_id": pages[idx + 1]["page_id"] if idx + 1 < len(pages) else None,
                "app": page.get("foreground_app") or "",
                "headline": (page.get("user_input") or "")[:48],
            }
        )
    return {"kind": "linear", "chain": chain}


def compute_heat_score(
    *,
    n_visit: int,
    l_interaction: int,
    last_visit_ms: int,
    current_ms: int | None = None,
    alpha: float = 1.0,
    beta: float = 0.85,
    gamma: float = 1.5,
    tau_hours: float = 24.0,
) -> float:
    """Compute FluxMem composite episode Heat Score H_segment."""
    ref_ms = current_ms if current_ms is not None else now_ms()
    age_hours = max(0.0, (ref_ms - last_visit_ms) / 3_600_000.0)
    recency = math.exp(-age_hours / max(1.0, tau_hours))
    return round(alpha * n_visit + beta * l_interaction + gamma * recency, 2)


# --- Optional Remote Embedding / Sub-Topic Client ---


@dataclass(kw_only=True)
class FluxMemSettings:
    auto_recall_mode: str = "hybrid"
    bmm_posterior_threshold: float = 0.65
    heat_promotion_threshold: float = 5.0
    stim_capacity: int = 6
    privacy_excluded_apps: str = "1Password,Keychain,Bitwarden,Bank,Stripe,银行,支付宝,微信支付"
    api_base_url: str = ""
    api_key: str = ""
    embedding_model: str = ""

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> FluxMemSettings:
        mode = str(raw.get("auto_recall_mode") or "hybrid").strip()
        if mode not in ("hybrid", "tool_only", "off"):
            mode = "hybrid"
        bmm = float(raw.get("bmm_posterior_threshold") or 0.65)
        heat = float(raw.get("heat_promotion_threshold") or 5.0)
        cap = int(raw.get("stim_capacity") or 6)
        return cls(
            auto_recall_mode=mode,
            bmm_posterior_threshold=max(0.40, min(0.95, bmm)),
            heat_promotion_threshold=max(2.0, min(20.0, heat)),
            stim_capacity=max(2, min(20, cap)),
            privacy_excluded_apps=str(
                raw.get("privacy_excluded_apps")
                or "1Password,Keychain,Bitwarden,Bank,Stripe,银行,支付宝,微信支付"
            ).strip(),
            api_base_url=str(raw.get("api_base_url") or "").strip().rstrip("/"),
            api_key=str(raw.get("api_key") or "").strip(),
            embedding_model=str(raw.get("embedding_model") or "").strip(),
        )

    def excluded_keywords(self) -> tuple[str, ...]:
        return tuple(
            part.strip().lower()
            for part in re.split(r"[,，;；\n]+", self.privacy_excluded_apps)
            if part.strip()
        )


@dataclass(kw_only=True)
class RecallHit:
    memory_id: str
    tier: str  # "LTSM" | "MTEM" | "STIM"
    category: str
    structure_type: str
    content: str
    slot: str = ""
    app_scope: str = ""
    raw_score: float = 0.0
    posterior: float = 0.0
    heat_score: float = 0.0
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "tier": self.tier,
            "category": self.category,
            "structure_type": self.structure_type,
            "content": self.content,
            "slot": self.slot,
            "app_scope": self.app_scope,
            "raw_score": round(self.raw_score, 4),
            "posterior": round(self.posterior, 4),
            "heat_score": round(self.heat_score, 2),
            "extra": self.extra,
        }


class FluxMemEngine:
    """Persistent SQLite-backed FluxMem STIM / MTEM / LTSM memory engine."""

    def __init__(self, db_path: Path, settings: FluxMemSettings | None = None) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings = settings or FluxMemSettings()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def update_settings(self, settings: FluxMemSettings) -> None:
        self.settings = settings

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                PRAGMA journal_mode = WAL;
                PRAGMA synchronous = NORMAL;

                CREATE TABLE IF NOT EXISTS stim_pages (
                    page_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    user_input TEXT NOT NULL,
                    agent_response TEXT NOT NULL,
                    foreground_app TEXT NOT NULL DEFAULT '',
                    keywords_json TEXT NOT NULL DEFAULT '[]',
                    entities_json TEXT NOT NULL DEFAULT '[]',
                    embedding_json TEXT NOT NULL DEFAULT '[]',
                    created_at_ms INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mtem_episodes (
                    episode_id TEXT PRIMARY KEY,
                    structure_type TEXT NOT NULL,
                    structure_reason TEXT NOT NULL DEFAULT '',
                    summary TEXT NOT NULL,
                    keywords_json TEXT NOT NULL DEFAULT '[]',
                    entities_json TEXT NOT NULL DEFAULT '[]',
                    primary_app TEXT NOT NULL DEFAULT '',
                    pages_json TEXT NOT NULL DEFAULT '[]',
                    structure_index_json TEXT NOT NULL DEFAULT '{}',
                    embedding_json TEXT NOT NULL DEFAULT '[]',
                    n_visit INTEGER NOT NULL DEFAULT 1,
                    l_interaction INTEGER NOT NULL DEFAULT 1,
                    heat_score REAL NOT NULL DEFAULT 1.0,
                    promoted_to_ltsm INTEGER NOT NULL DEFAULT 0,
                    created_at_ms INTEGER NOT NULL,
                    last_visit_ms INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ltsm_entries (
                    entry_id TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    slot TEXT NOT NULL DEFAULT '',
                    app_scope TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    entities_json TEXT NOT NULL DEFAULT '[]',
                    embedding_json TEXT NOT NULL DEFAULT '[]',
                    confidence REAL NOT NULL DEFAULT 0.85,
                    use_count INTEGER NOT NULL DEFAULT 1,
                    pinned INTEGER NOT NULL DEFAULT 0,
                    source_episode_id TEXT NOT NULL DEFAULT '',
                    revision_history_json TEXT NOT NULL DEFAULT '[]',
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL
                );
                """
            )

    def is_private_context(
        self, foreground_app: str | None, *, is_private_flag: bool = False
    ) -> bool:
        if is_private_flag:
            return True
        if not foreground_app:
            return False
        fg_low = foreground_app.lower()
        return any(kw in fg_low for kw in self.settings.excluded_keywords())

    def _embed(self, text: str, *, allow_remote: bool = False) -> list[float]:
        if allow_remote and self.settings.api_base_url and self.settings.embedding_model:
            remote_vec = self._try_remote_embedding(text)
            if remote_vec:
                return remote_vec
        return local_semantic_embedding(text)

    @staticmethod
    def _dense_similarity(
        q_local: list[float],
        q_remote: list[float] | None,
        stored_emb: list[float],
        fallback_text: str,
    ) -> float:
        """Compare embeddings within a matching vector space, falling back to local hashing."""
        if q_remote is not None and len(stored_emb) == len(q_remote):
            return max(0.0, cosine_similarity(q_remote, stored_emb))
        if len(stored_emb) == LOCAL_EMBED_DIM:
            return max(0.0, cosine_similarity(q_local, stored_emb))
        return max(0.0, cosine_similarity(q_local, local_semantic_embedding(fallback_text)))

    def _try_remote_embedding(self, text: str) -> list[float] | None:
        safe_base = _validate_outbound_base_url(self.settings.api_base_url)
        if safe_base is None:
            return None
        url = f"{safe_base}/embeddings"
        headers = {"Content-Type": "application/json"}
        if self.settings.api_key:
            headers["Authorization"] = f"Bearer {self.settings.api_key}"
        payload = json.dumps({"model": self.settings.embedding_model, "input": text[:2000]}).encode(
            "utf-8"
        )
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        opener = urllib.request.build_opener(_NoRedirectHandler())
        try:
            with opener.open(req, timeout=1.5) as resp:
                raw = resp.read(_MAX_EMBED_RESPONSE_BYTES + 1)
            if len(raw) > _MAX_EMBED_RESPONSE_BYTES:
                return None
            body = json.loads(raw.decode("utf-8"))
            vec = body["data"][0]["embedding"]
            if isinstance(vec, list) and vec and isinstance(vec[0], (int, float)):
                vals = [float(v) for v in vec]
                norm = math.sqrt(sum(v * v for v in vals))
                return [round(v / norm, 6) for v in vals] if norm > 1e-12 else None
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError, IndexError, OSError):
            return None
        return None

    # --- Write Path: STIM Ingestion, Explicit Extraction & MTEM Flush ---

    def record_turn(
        self,
        *,
        session_id: str,
        user_input: str,
        agent_response: str = "",
        foreground_app: str = "",
        is_private: bool = False,
    ) -> dict[str, Any]:
        """Ingest a non-private turn into STIM, extract explicit user rules, and flush if full."""
        clean_user = user_input.strip()
        clean_agent = agent_response.strip()
        if not clean_user and not clean_agent:
            return {"stored": False, "reason": "empty"}
        if self.is_private_context(foreground_app, is_private_flag=is_private):
            return {"stored": False, "reason": "private_window"}

        ts_ms = now_ms()
        combined = f"{clean_user}\n{clean_agent}".strip()
        keywords, entities = extract_keywords_and_entities(combined, foreground_app)
        emb = self._embed(combined)
        page_id = _gen_id("stim")

        with self._conn:
            self._conn.execute(
                """
                INSERT INTO stim_pages (
                    page_id, session_id, user_input, agent_response, foreground_app,
                    keywords_json, entities_json, embedding_json, created_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    page_id,
                    session_id or "default",
                    clean_user,
                    clean_agent,
                    foreground_app.strip(),
                    json.dumps(keywords, ensure_ascii=False),
                    json.dumps(entities, ensure_ascii=False),
                    json.dumps(emb),
                    ts_ms,
                ),
            )

        auto_ltsm = self._extract_explicit_ltsm(clean_user, foreground_app)
        stim_count = self._count_table("stim_pages")
        flushed_episode_id: str | None = None
        if stim_count >= self.settings.stim_capacity:
            flush_res = self.flush_stim_to_mtem()
            flushed_episode_id = flush_res.get("episode_id")

        return {
            "stored": True,
            "page_id": page_id,
            "auto_ltsm_ids": [item["entry_id"] for item in auto_ltsm],
            "flushed_episode_id": flushed_episode_id,
        }

    def update_stim_response(self, page_id: str, agent_response: str) -> bool:
        """Coalesce a sealed assistant caption onto an existing buffered STIM turn in place."""
        clean_agent = agent_response.strip()
        if not page_id or not clean_agent:
            return False
        row = self._conn.execute(
            "SELECT user_input, foreground_app FROM stim_pages WHERE page_id = ?",
            (page_id,),
        ).fetchone()
        if row is None:
            return False
        clean_user = str(row["user_input"] or "").strip()
        fg = str(row["foreground_app"] or "").strip()
        combined = f"{clean_user}\n{clean_agent}".strip()
        keywords, entities = extract_keywords_and_entities(combined, fg)
        emb = self._embed(combined, allow_remote=False)
        with self._conn:
            cur = self._conn.execute(
                """
                UPDATE stim_pages
                SET agent_response = ?, keywords_json = ?, entities_json = ?, embedding_json = ?
                WHERE page_id = ?
                """,
                (
                    clean_agent,
                    json.dumps(keywords, ensure_ascii=False),
                    json.dumps(entities, ensure_ascii=False),
                    json.dumps(emb),
                    page_id,
                ),
            )
        return cur.rowcount > 0

    def _extract_explicit_ltsm(self, user_input: str, foreground_app: str) -> list[dict[str, Any]]:
        created: list[dict[str, Any]] = []
        if len(user_input) < 5:
            return created
        for category, slot_prefix, pattern in _EXPLICIT_REMEMBER_PATTERNS:
            m = pattern.search(user_input)
            if not m:
                continue
            groups = [g.strip() for g in m.groups() if g and g.strip()]
            if not groups:
                continue
            if category == "workflow" and len(groups) == 2:
                app_hint, body = groups[0], groups[1]
            else:
                app_hint = extract_app_name(foreground_app) if category == "workflow" else ""
                body = groups[-1]
            body_clean = body.rstrip("。！？.!? ")
            if len(body_clean) < 4:
                continue
            kw, ents = extract_keywords_and_entities(body_clean, app_hint)
            slot_seed = ents[0].lower() if ents else (kw[0] if kw else "")
            slot = f"{slot_prefix}:{slot_seed}" if slot_seed else ""
            rec = self.remember(
                content=user_input.strip(),
                category=category,
                slot=slot,
                app_scope=app_hint,
                pinned=(category == "profile"),
            )
            created.append(rec)
            break
        return created

    def flush_stim_to_mtem(self) -> dict[str, Any]:
        """Flush buffered STIM pages into structure-adaptive MTEM episodes and promote hot ones."""
        rows = self._conn.execute(
            "SELECT * FROM stim_pages ORDER BY created_at_ms ASC"
        ).fetchall()
        if not rows:
            return {"flushed": 0, "episode_id": None}

        pages: list[dict[str, Any]] = []
        all_kw: list[str] = []
        all_ent: list[str] = []
        app_counts: dict[str, int] = defaultdict(int)

        for row in rows:
            p_kw = json.loads(row["keywords_json"])
            p_ent = json.loads(row["entities_json"])
            fg = str(row["foreground_app"] or "").strip()
            app_name = extract_app_name(fg)
            if app_name:
                app_counts[app_name] += 1
            for k in p_kw:
                if k not in all_kw:
                    all_kw.append(k)
            for e in p_ent:
                if e not in all_ent:
                    all_ent.append(e)
            pages.append(
                {
                    "page_id": row["page_id"],
                    "session_id": row["session_id"],
                    "user_input": row["user_input"],
                    "agent_response": row["agent_response"],
                    "foreground_app": fg,
                    "keywords": p_kw,
                    "entities": p_ent,
                    "created_at_ms": row["created_at_ms"],
                }
            )

        primary_app = max(app_counts.items(), key=lambda kv: kv[1])[0] if app_counts else ""
        summary = self._summarize_pages(pages, all_ent, all_kw, primary_app)
        summary_emb = self._embed(summary + " " + " ".join(all_ent + all_kw[:10]))

        # Check GoAlice/FluxMem 3-way weighted similarity (50% dense + 30% entity + 20% keyword)
        # against existing MTEM episodes for seamless incremental session merging.
        merged_ep_id = self._try_merge_into_existing_episode(
            pages=pages,
            summary_emb=summary_emb,
            entities=all_ent,
            keywords=all_kw,
            primary_app=primary_app,
        )
        ts_ms = now_ms()
        if merged_ep_id is not None:
            with self._conn:
                self._conn.execute("DELETE FROM stim_pages")
            self._promote_hot_episodes()
            return {"flushed": len(pages), "episode_id": merged_ep_id, "merged": True}

        decision = select_adaptive_structure(pages)
        struct_index = build_structure_index(decision.structure_type, pages)
        ep_id = _gen_id("mtem")
        heat = compute_heat_score(
            n_visit=1, l_interaction=len(pages), last_visit_ms=ts_ms, current_ms=ts_ms
        )

        with self._conn:
            self._conn.execute(
                """
                INSERT INTO mtem_episodes (
                    episode_id, structure_type, structure_reason, summary,
                    keywords_json, entities_json, primary_app, pages_json,
                    structure_index_json, embedding_json, n_visit, l_interaction,
                    heat_score, promoted_to_ltsm, created_at_ms, last_visit_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    ep_id,
                    decision.structure_type,
                    decision.reason,
                    summary,
                    json.dumps(all_kw[:20], ensure_ascii=False),
                    json.dumps(all_ent[:16], ensure_ascii=False),
                    primary_app,
                    json.dumps(pages, ensure_ascii=False),
                    json.dumps(struct_index, ensure_ascii=False),
                    json.dumps(summary_emb),
                    1,
                    len(pages),
                    heat,
                    ts_ms,
                    ts_ms,
                ),
            )
            self._conn.execute("DELETE FROM stim_pages")

        self._promote_hot_episodes()
        return {
            "flushed": len(pages),
            "episode_id": ep_id,
            "structure_type": decision.structure_type,
            "merged": False,
        }

    def _try_merge_into_existing_episode(
        self,
        *,
        pages: list[dict[str, Any]],
        summary_emb: list[float],
        entities: list[str],
        keywords: list[str],
        primary_app: str,
    ) -> str | None:
        rows = self._conn.execute(
            "SELECT * FROM mtem_episodes ORDER BY last_visit_ms DESC LIMIT 32"
        ).fetchall()
        if not rows:
            return None

        best_row: sqlite3.Row | None = None
        best_score = 0.0
        for row in rows:
            ep_emb = json.loads(row["embedding_json"])
            ep_ent = json.loads(row["entities_json"])
            ep_kw = json.loads(row["keywords_json"])
            ep_fallback = f"{row['summary']} {' '.join(ep_ent + ep_kw[:10])}"
            dense_sim = self._dense_similarity(summary_emb, None, ep_emb, ep_fallback)
            ent_sim = jaccard_similarity(entities, ep_ent)
            kw_sim = jaccard_similarity(keywords, ep_kw)
            # GoAlice FluxMem 3-way session classification formula (50% / 30% / 20%)
            combined = 0.50 * dense_sim + 0.30 * ent_sim + 0.20 * kw_sim
            if combined > best_score:
                best_score = combined
                best_row = row

        if best_row is None or best_score < 0.42:
            return None

        ep_id = str(best_row["episode_id"])
        existing_pages = json.loads(best_row["pages_json"])
        merged_pages = (existing_pages + pages)[-36:]
        merged_ent = list(dict.fromkeys([*json.loads(best_row["entities_json"]), *entities]))[:20]
        merged_kw = list(dict.fromkeys([*json.loads(best_row["keywords_json"]), *keywords]))[:24]
        app = primary_app or str(best_row["primary_app"] or "")

        decision = select_adaptive_structure(merged_pages)
        struct_index = build_structure_index(decision.structure_type, merged_pages)
        new_summary = self._summarize_pages(merged_pages, merged_ent, merged_kw, app)
        new_emb = self._embed(new_summary + " " + " ".join(merged_ent + merged_kw[:10]))
        ts_ms = now_ms()
        n_visit = int(best_row["n_visit"]) + 1
        heat = compute_heat_score(
            n_visit=n_visit,
            l_interaction=len(merged_pages),
            last_visit_ms=ts_ms,
            current_ms=ts_ms,
        )

        with self._conn:
            self._conn.execute(
                """
                UPDATE mtem_episodes
                SET structure_type = ?, structure_reason = ?, summary = ?,
                    keywords_json = ?, entities_json = ?, primary_app = ?,
                    pages_json = ?, structure_index_json = ?, embedding_json = ?,
                    n_visit = ?, l_interaction = ?, heat_score = ?, last_visit_ms = ?
                WHERE episode_id = ?
                """,
                (
                    decision.structure_type,
                    decision.reason,
                    new_summary,
                    json.dumps(merged_kw, ensure_ascii=False),
                    json.dumps(merged_ent, ensure_ascii=False),
                    app,
                    json.dumps(merged_pages, ensure_ascii=False),
                    json.dumps(struct_index, ensure_ascii=False),
                    json.dumps(new_emb),
                    n_visit,
                    len(merged_pages),
                    heat,
                    ts_ms,
                    ep_id,
                ),
            )
        return ep_id

    @staticmethod
    def _summarize_pages(
        pages: list[dict[str, Any]],
        entities: list[str],
        keywords: list[str],
        primary_app: str,
    ) -> str:
        first_user = (pages[0].get("user_input") or "").strip().replace("\n", " ")[:64]
        last_user = (pages[-1].get("user_input") or "").strip().replace("\n", " ")[:64]
        prefix = f"[{primary_app}] " if primary_app else ""
        ent_part = f" ({', '.join(entities[:5])})" if entities else ""
        if len(pages) == 1 or first_user == last_user:
            return f"{prefix}{first_user}{ent_part}".strip()
        kw_part = f" · {', '.join(keywords[:4])}" if keywords else ""
        return f"{prefix}{first_user} -> {last_user}{ent_part}{kw_part}".strip()

    # --- LTSM Explicit & Heat-Promoted Operations + MemoryManager Cycle ---

    def remember(
        self,
        *,
        content: str,
        category: str = "fact",
        slot: str = "",
        app_scope: str = "",
        entities: list[str] | None = None,
        pinned: bool = False,
        confidence: float = 0.90,
        source_episode_id: str = "",
        allow_remote: bool = False,
    ) -> dict[str, Any]:
        """Insert or slot-revise a durable entry in Long-Term Memory (LTSM)."""
        clean_content = content.strip()
        if not clean_content:
            raise ValueError("Memory content must not be empty")
        cat = category if category in ("profile", "fact", "workflow") else "fact"
        clean_slot = slot.strip().lower()[:64]
        clean_app = extract_app_name(app_scope)
        _, auto_ents = extract_keywords_and_entities(clean_content, clean_app)
        merged_ents = list(dict.fromkeys([*(entities or []), *auto_ents]))[:12]
        emb = self._embed(
            f"{clean_app} {clean_slot} {clean_content}".strip(),
            allow_remote=allow_remote,
        )
        ts_ms = now_ms()

        # 1. Exact duplicate consolidation
        dup_row = self._conn.execute(
            "SELECT * FROM ltsm_entries WHERE LOWER(content) = LOWER(?) LIMIT 1",
            (clean_content,),
        ).fetchone()
        if dup_row is not None:
            entry_id = str(dup_row["entry_id"])
            new_uses = int(dup_row["use_count"]) + 1
            new_pin = 1 if (pinned or int(dup_row["pinned"]) == 1) else 0
            with self._conn:
                self._conn.execute(
                    """
                    UPDATE ltsm_entries
                    SET use_count = ?, pinned = ?, confidence = MAX(confidence, ?),
                        updated_at_ms = ?
                    WHERE entry_id = ?
                    """,
                    (new_uses, new_pin, confidence, ts_ms, entry_id),
                )
            return {
                "entry_id": entry_id,
                "action": "consolidated",
                "category": cat,
                "slot": clean_slot or str(dup_row["slot"]),
                "content": clean_content,
            }

        # 2. Slot-conflict revision (FluxMem MemoryManager Phase-2 Revision)
        if clean_slot:
            slot_row = self._conn.execute(
                "SELECT * FROM ltsm_entries WHERE slot = ? AND app_scope = ? LIMIT 1",
                (clean_slot, clean_app),
            ).fetchone()
            if slot_row is not None:
                entry_id = str(slot_row["entry_id"])
                prev_content = str(slot_row["content"])
                _, prev_ents = extract_keywords_and_entities(prev_content, clean_app)
                new_low = clean_content.lower()
                dropped_ents = [
                    pe.lower()
                    for pe in prev_ents
                    if len(pe) >= 3
                    and pe.lower() not in new_low
                    and pe.lower() != clean_app.lower()
                ]
                history = json.loads(slot_row["revision_history_json"])
                history.append(
                    {
                        "previous_content": prev_content,
                        "revised_at_ms": ts_ms,
                    }
                )
                history = history[-8:]
                new_pin = 1 if (pinned or int(slot_row["pinned"]) == 1) else 0
                with self._conn:
                    self._conn.execute(
                        """
                        UPDATE ltsm_entries
                        SET category = ?, content = ?, entities_json = ?, embedding_json = ?,
                            confidence = ?, use_count = use_count + 1, pinned = ?,
                            revision_history_json = ?, updated_at_ms = ?
                        WHERE entry_id = ?
                        """,
                        (
                            cat,
                            clean_content,
                            json.dumps(merged_ents, ensure_ascii=False),
                            json.dumps(emb),
                            confidence,
                            new_pin,
                            json.dumps(history, ensure_ascii=False),
                            ts_ms,
                            entry_id,
                        ),
                    )
                    for dropped in dropped_ents:
                        self._conn.execute(
                            """
                            DELETE FROM ltsm_entries
                            WHERE entry_id != ?
                              AND (slot = '' OR INSTR(slot, ':') > 0)
                              AND LOWER(content) LIKE ? ESCAPE '\\'
                            """,
                            (entry_id, f"%{_escape_like(dropped)}%"),
                        )
                return {
                    "entry_id": entry_id,
                    "action": "revised_slot",
                    "category": cat,
                    "slot": clean_slot,
                    "content": clean_content,
                    "previous_content": prev_content,
                }

        entry_id = _gen_id("ltsm")
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO ltsm_entries (
                    entry_id, category, slot, app_scope, content,
                    entities_json, embedding_json, confidence, use_count,
                    pinned, source_episode_id, revision_history_json,
                    created_at_ms, updated_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, '[]', ?, ?)
                """,
                (
                    entry_id,
                    cat,
                    clean_slot,
                    clean_app,
                    clean_content,
                    json.dumps(merged_ents, ensure_ascii=False),
                    json.dumps(emb),
                    confidence,
                    1 if pinned else 0,
                    source_episode_id,
                    ts_ms,
                    ts_ms,
                ),
            )
        return {
            "entry_id": entry_id,
            "action": "created",
            "category": cat,
            "slot": clean_slot,
            "content": clean_content,
        }

    def _superseded_cutoffs(self) -> dict[str, int]:
        """Return `{superseded_entity_low: revised_at_ms}` from LTSM slot revision histories."""
        cutoffs: dict[str, int] = {}
        rows = self._conn.execute(
            "SELECT content, app_scope, revision_history_json, updated_at_ms FROM ltsm_entries"
        ).fetchall()
        for row in rows:
            rev_hist = json.loads(row["revision_history_json"] or "[]")
            if not isinstance(rev_hist, list) or not rev_hist:
                continue
            cur_low = str(row["content"] or "").lower()
            app_low = str(row["app_scope"] or "").lower()
            updated_ms = int(row["updated_at_ms"])
            for rev in rev_hist:
                if not isinstance(rev, dict):
                    continue
                prev_txt = str(rev.get("previous_content") or "")
                rev_ms = int(rev.get("revised_at_ms") or updated_ms)
                _, prev_ents = extract_keywords_and_entities(prev_txt)
                for pe in prev_ents:
                    pe_low = pe.lower()
                    if len(pe_low) >= 3 and pe_low not in cur_low and pe_low != app_low:
                        cutoffs[pe_low] = max(cutoffs.get(pe_low, 0), rev_ms)
        return cutoffs

    def _promote_hot_episodes(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT * FROM mtem_episodes WHERE promoted_to_ltsm = 0 AND heat_score >= ?",
            (self.settings.heat_promotion_threshold,),
        ).fetchall()
        superseded = self._superseded_cutoffs()
        promoted_ids: list[str] = []
        for row in rows:
            ep_id = str(row["episode_id"])
            summary = str(row["summary"])
            if superseded:
                ep_created_ms = int(row["created_at_ms"])
                sum_low = summary.lower()
                if any(
                    term in sum_low and ep_created_ms <= cutoff_ms
                    for term, cutoff_ms in superseded.items()
                ):
                    with self._conn:
                        self._conn.execute(
                            "UPDATE mtem_episodes SET promoted_to_ltsm = -1 WHERE episode_id = ?",
                            (ep_id,),
                        )
                    continue
            app = str(row["primary_app"] or "")
            ents = json.loads(row["entities_json"])
            cat = "workflow" if app else "fact"
            slot = f"hot_topic:{ents[0].lower()}" if ents else ""
            rec = self.remember(
                content=summary,
                category=cat,
                slot=slot,
                app_scope=app,
                entities=ents,
                confidence=0.82,
                source_episode_id=ep_id,
            )
            with self._conn:
                self._conn.execute(
                    "UPDATE mtem_episodes SET promoted_to_ltsm = 1 WHERE episode_id = ?",
                    (ep_id,),
                )
            promoted_ids.append(rec["entry_id"])
        return promoted_ids

    def run_maintenance_cycle(self, *, max_ltsm_entries: int = 120) -> dict[str, Any]:
        """Run FluxMem consolidation, heat refresh, promotion, and utility pruning."""
        flush_res = self.flush_stim_to_mtem()
        ts_ms = now_ms()
        ep_rows = self._conn.execute("SELECT * FROM mtem_episodes").fetchall()
        with self._conn:
            for row in ep_rows:
                new_heat = compute_heat_score(
                    n_visit=int(row["n_visit"]),
                    l_interaction=int(row["l_interaction"]),
                    last_visit_ms=int(row["last_visit_ms"]),
                    current_ms=ts_ms,
                )
                self._conn.execute(
                    "UPDATE mtem_episodes SET heat_score = ? WHERE episode_id = ?",
                    (new_heat, row["episode_id"]),
                )
        promoted = self._promote_hot_episodes()

        # Utility pruning on unpinned LTSM entries when exceeding cap
        ltsm_rows = self._conn.execute("SELECT * FROM ltsm_entries").fetchall()
        pruned_count = 0
        if len(ltsm_rows) > max_ltsm_entries:
            scored: list[tuple[float, str]] = []
            for row in ltsm_rows:
                if int(row["pinned"]) == 1:
                    continue
                age_days = max(0.0, (ts_ms - int(row["updated_at_ms"])) / 86_400_000.0)
                utility = (
                    1.0 * math.log1p(int(row["use_count"]))
                    + 1.0 * math.exp(-age_days / 30.0)
                    + 0.5 * float(row["confidence"])
                )
                scored.append((utility, str(row["entry_id"])))
            scored.sort(key=lambda item: item[0])
            excess = len(ltsm_rows) - max_ltsm_entries
            to_drop = [eid for _, eid in scored[:excess]]
            if to_drop:
                placeholders = ",".join("?" for _ in to_drop)
                with self._conn:
                    self._conn.execute(
                        f"DELETE FROM ltsm_entries WHERE entry_id IN ({placeholders})",
                        to_drop,
                    )
                pruned_count = len(to_drop)

        return {
            "flushed_pages": flush_res.get("flushed", 0),
            "promoted_ltsm_ids": promoted,
            "pruned_ltsm": pruned_count,
        }

    def forget(self, target: str) -> dict[str, Any]:
        clean = target.strip()
        if not clean:
            return {"deleted": 0}
        deleted = 0
        with self._conn:
            for col in ("entry_id", "slot"):
                cur = self._conn.execute(
                    f"DELETE FROM ltsm_entries WHERE LOWER({col}) = LOWER(?)", (clean,)
                )
                deleted += cur.rowcount
            cur_ep = self._conn.execute(
                "DELETE FROM mtem_episodes WHERE LOWER(episode_id) = LOWER(?)", (clean,)
            )
            deleted += cur_ep.rowcount
            cur_st = self._conn.execute(
                "DELETE FROM stim_pages WHERE LOWER(page_id) = LOWER(?)", (clean,)
            )
            deleted += cur_st.rowcount
            if deleted == 0:
                min_len = 2 if _CJK_CHAR_RE.search(clean) else 3
                if len(clean) >= min_len:
                    like_pat = f"%{_escape_like(clean.lower())}%"
                    cur_like = self._conn.execute(
                        "DELETE FROM ltsm_entries WHERE LOWER(content) LIKE ? ESCAPE '\\'",
                        (like_pat,),
                    )
                    deleted += cur_like.rowcount
                    if deleted == 0:
                        cur_ep_like = self._conn.execute(
                            "DELETE FROM mtem_episodes WHERE LOWER(summary) LIKE ? ESCAPE '\\'",
                            (like_pat,),
                        )
                        deleted += cur_ep_like.rowcount
        return {"deleted": deleted, "target": clean}

    def toggle_pin(self, entry_id: str, pinned: bool) -> bool:
        with self._conn:
            cur = self._conn.execute(
                "UPDATE ltsm_entries SET pinned = ?, updated_at_ms = ? WHERE entry_id = ?",
                (1 if pinned else 0, now_ms(), entry_id),
            )
        return cur.rowcount > 0

    # --- Read Path: Hybrid Dense + BM25 + Structure Traversal + BMM Gate ---

    def recall(
        self,
        query: str,
        *,
        structure_override: str = "auto",
        app_scope: str = "",
        limit: int = 5,
        tau_override: float | None = None,
        record_visit: bool = True,
        allow_remote: bool = True,
    ) -> list[RecallHit]:
        """Retrieve memories across LTSM, structure-adaptive MTEM, and STIM via BMM gating."""
        clean_q = query.strip()
        if not clean_q:
            return []

        q_local = local_semantic_embedding(clean_q)
        q_remote = (
            self._try_remote_embedding(clean_q)
            if (allow_remote and self.settings.api_base_url and self.settings.embedding_model)
            else None
        )
        q_tokens = tokenize_bilingual(clean_q)
        _, q_entities = extract_keywords_and_entities(clean_q, app_scope)
        q_ent_low = {e.lower() for e in q_entities}
        app_low = extract_app_name(app_scope).lower()

        candidates: list[RecallHit] = []
        docs_tokens: list[list[str]] = []
        dense_scores: list[float] = []
        superseded_before_ms = self._superseded_cutoffs()

        # 1. LTSM candidates
        for row in self._conn.execute("SELECT * FROM ltsm_entries").fetchall():
            content = str(row["content"])
            r_app = str(row["app_scope"] or "")
            r_slot = str(row["slot"] or "")
            r_ents = json.loads(row["entities_json"])
            emb = json.loads(row["embedding_json"])
            d_sim = self._dense_similarity(
                q_local, q_remote, emb, f"{r_app} {r_slot} {content}".strip()
            )
            if app_low and r_app and app_low in r_app.lower():
                d_sim = min(1.0, d_sim + 0.14)
            if q_ent_low and ({e.lower() for e in r_ents} & q_ent_low):
                d_sim = min(1.0, d_sim + 0.15)
            candidates.append(
                RecallHit(
                    memory_id=str(row["entry_id"]),
                    tier="LTSM",
                    category=str(row["category"]),
                    structure_type="semantic",
                    content=content,
                    slot=r_slot,
                    app_scope=r_app,
                    heat_score=round(float(row["use_count"]) + float(row["confidence"]), 2),
                    extra={"pinned": bool(row["pinned"]), "entities": r_ents},
                )
            )
            docs_tokens.append(tokenize_bilingual(f"{r_app} {r_slot} {content}"))
            dense_scores.append(d_sim)

        # 2. MTEM structure-adaptive candidates (Linear / Graph / Hierarchy)
        for row in self._conn.execute("SELECT * FROM mtem_episodes").fetchall():
            ep_created_ms = int(row["created_at_ms"])
            if superseded_before_ms:
                ep_blob_low = f"{row['summary']} {row['pages_json']}".lower()
                if any(
                    term in ep_blob_low and ep_created_ms <= cutoff_ms
                    for term, cutoff_ms in superseded_before_ms.items()
                ):
                    continue
            ep_id = str(row["episode_id"])
            native_struct = str(row["structure_type"])
            active_struct = (
                structure_override
                if structure_override in ("linear", "graph", "hierarchy")
                else native_struct
            )
            pages = json.loads(row["pages_json"])
            struct_index = (
                json.loads(row["structure_index_json"])
                if active_struct == native_struct
                else build_structure_index(active_struct, pages)
            )
            snippet, struct_bonus, matched_meta = self._traverse_mtem_structure(
                active_struct=active_struct,
                summary=str(row["summary"]),
                pages=pages,
                struct_index=struct_index,
                q_tokens=q_tokens,
                q_ent_low=q_ent_low,
            )
            emb = json.loads(row["embedding_json"])
            r_app = str(row["primary_app"] or "")
            ep_ents = json.loads(row["entities_json"])
            ep_kws = json.loads(row["keywords_json"])
            ep_fallback = f"{row['summary']} {' '.join(ep_ents + ep_kws[:10])}"
            d_sim = self._dense_similarity(q_local, q_remote, emb, ep_fallback) + struct_bonus
            if app_low and r_app and app_low in r_app.lower():
                d_sim += 0.10
            d_sim = min(1.0, d_sim)

            candidates.append(
                RecallHit(
                    memory_id=ep_id,
                    tier="MTEM",
                    category="episode",
                    structure_type=active_struct,
                    content=snippet,
                    app_scope=r_app,
                    heat_score=float(row["heat_score"]),
                    extra={
                        "native_structure": native_struct,
                        "summary": str(row["summary"]),
                        **matched_meta,
                    },
                )
            )
            docs_tokens.append(tokenize_bilingual(f"{r_app} {row['summary']} {snippet}"))
            dense_scores.append(d_sim)

        # 3. STIM recent buffered pages
        for row in self._conn.execute("SELECT * FROM stim_pages").fetchall():
            text = f"User: {row['user_input']} | Assistant: {row['agent_response']}".strip(" |")
            if superseded_before_ms:
                st_created_ms = int(row["created_at_ms"])
                text_low = text.lower()
                if any(
                    term in text_low and st_created_ms <= cutoff_ms
                    for term, cutoff_ms in superseded_before_ms.items()
                ):
                    continue
            emb = json.loads(row["embedding_json"])
            r_app = str(row["foreground_app"] or "")
            raw_combined = f"{row['user_input']}\n{row['agent_response']}".strip()
            d_sim = self._dense_similarity(q_local, q_remote, emb, raw_combined)
            candidates.append(
                RecallHit(
                    memory_id=str(row["page_id"]),
                    tier="STIM",
                    category="short_term",
                    structure_type="buffer",
                    content=text[:240],
                    app_scope=r_app,
                    heat_score=1.0,
                )
            )
            docs_tokens.append(tokenize_bilingual(f"{r_app} {text}"))
            dense_scores.append(d_sim)

        if not candidates:
            return []

        # Hybrid RRF + calibrated magnitude blend -> BMM 2-component EM probabilistic gate
        bm25_scores = compute_bm25_scores(q_tokens, docs_tokens)
        max_bm25 = max(bm25_scores) if bm25_scores else 0.0
        bm25_denom = max(max_bm25, 3.4)
        norm_bm25 = [s / bm25_denom for s in bm25_scores]

        n_cand = len(candidates)
        dense_rank = {
            idx: rank
            for rank, idx in enumerate(
                sorted(range(n_cand), key=lambda i: dense_scores[i], reverse=True)
            )
        }
        bm25_rank = {
            idx: rank
            for rank, idx in enumerate(
                sorted(range(n_cand), key=lambda i: bm25_scores[i], reverse=True)
            )
        }
        rrf_k = 20.0
        fused_scores: list[float] = []
        for idx in range(n_cand):
            rrf = 0.5 * (rrf_k / (rrf_k + dense_rank[idx])) + 0.5 * (
                rrf_k / (rrf_k + bm25_rank[idx])
            )
            mag = 0.55 * dense_scores[idx] + 0.45 * norm_bm25[idx]
            fused = 0.72 * mag + 0.28 * rrf * mag * 1.35
            candidates[idx].raw_score = min(0.99, fused)
            fused_scores.append(candidates[idx].raw_score)

        tau = tau_override if tau_override is not None else self.settings.bmm_posterior_threshold
        posteriors, accepted_indices = bmm_gate_posteriors(
            fused_scores,
            tau_bmm=tau,
            m_min=0,
            min_raw_floor=0.20,
        )
        for idx, post in enumerate(posteriors):
            candidates[idx].posterior = post

        selected = [candidates[idx] for idx in accepted_indices[: max(1, min(10, limit))]]

        if record_visit and selected:
            ts_ms = now_ms()
            with self._conn:
                for hit in selected:
                    if hit.tier == "LTSM":
                        self._conn.execute(
                            "UPDATE ltsm_entries SET use_count = use_count + 1 WHERE entry_id = ?",
                            (hit.memory_id,),
                        )
                    elif hit.tier == "MTEM":
                        row = self._conn.execute(
                            "SELECT n_visit, l_interaction FROM mtem_episodes WHERE episode_id = ?",
                            (hit.memory_id,),
                        ).fetchone()
                        if row is not None:
                            nv = int(row["n_visit"]) + 1
                            nh = compute_heat_score(
                                n_visit=nv,
                                l_interaction=int(row["l_interaction"]),
                                last_visit_ms=ts_ms,
                                current_ms=ts_ms,
                            )
                            self._conn.execute(
                                """
                                UPDATE mtem_episodes
                                SET n_visit = ?, heat_score = ?, last_visit_ms = ?
                                WHERE episode_id = ?
                                """,
                                (nv, nh, ts_ms, hit.memory_id),
                            )
            self._promote_hot_episodes()

        return selected

    @staticmethod
    def _traverse_mtem_structure(
        *,
        active_struct: str,
        summary: str,
        pages: list[dict[str, Any]],
        struct_index: dict[str, Any],
        q_tokens: list[str],
        q_ent_low: set[str],
    ) -> tuple[str, float, dict[str, Any]]:
        """Execute structure-specific retrieval over Linear chain, Entity Graph, or Topic Tree."""
        if not pages:
            return (summary, 0.0, {})
        page_by_id = {str(p["page_id"]): p for p in pages}
        page_docs = [
            tokenize_bilingual(f"{p.get('user_input', '')} {p.get('agent_response', '')}")
            for p in pages
        ]
        bm25 = compute_bm25_scores(q_tokens, page_docs)

        if active_struct == "graph":
            # 1-hop & 2-hop entity neighborhood expansion
            nodes = struct_index.get("nodes") or []
            edges = struct_index.get("edges") or []
            seed_ents = {
                n["id"]
                for n in nodes
                if n["id"] in q_ent_low or any(qt in n["id"] for qt in q_tokens if len(qt) >= 2)
            }
            hop1_ents = set(seed_ents)
            rel_labels: list[str] = []
            for edge in edges:
                s_id, t_id = edge.get("source_id"), edge.get("target_id")
                if s_id in seed_ents or t_id in seed_ents:
                    hop1_ents.add(s_id)
                    hop1_ents.add(t_id)
                    rel_labels.append(f"{edge['source']} <-> {edge['target']}")
            matched_pids: list[str] = []
            for n in nodes:
                if n["id"] in hop1_ents:
                    for pid in n.get("page_ids") or []:
                        if pid not in matched_pids:
                            matched_pids.append(pid)
            picked = [page_by_id[pid] for pid in matched_pids[:3] if pid in page_by_id]
            if not picked:
                best_idx = max(range(len(pages)), key=lambda i: bm25[i])
                picked = [pages[best_idx]]
            lines = [
                (
                    f"{p.get('user_input', '')[:160]} -> {p.get('agent_response', '')[:140]}"
                ).strip(" ->")
                for p in picked
            ]
            rel_note = f" [Graph: {', '.join(rel_labels[:3])}]" if rel_labels else ""
            bonus = 0.16 if seed_ents else 0.0
            return (
                f"{summary}{rel_note} | " + " ; ".join(lines),
                bonus,
                {"relations": rel_labels[:4]},
            )

        if active_struct == "hierarchy":
            # Top-down branch match -> DFS leaf extraction
            branches = struct_index.get("branches") or []
            best_branch: dict[str, Any] | None = None
            best_b_score = -1.0
            q_set = set(q_tokens)
            for branch in branches:
                b_text = branch.get("label", "") + " " + " ".join(branch.get("keywords") or [])
                b_toks = set(tokenize_bilingual(b_text))
                overlap = len(q_set & b_toks) / max(1, len(q_set))
                if overlap > best_b_score:
                    best_b_score = overlap
                    best_branch = branch
            if best_branch is not None and best_b_score > 0:
                pids = best_branch.get("page_ids") or []
                picked = [page_by_id[pid] for pid in pids[:3] if pid in page_by_id]
                lines = [
                    (
                        f"{p.get('user_input', '')[:160]} -> {p.get('agent_response', '')[:120]}"
                    ).strip(" ->")
                    for p in picked
                ]
                return (
                    f"{summary} [Branch {best_branch['label']}] | " + " ; ".join(lines),
                    min(0.14, best_b_score * 0.25),
                    {"branch": best_branch["label"]},
                )

        # Linear structure: return best step + immediate causal neighbors (prev/next steps)
        best_idx = max(range(len(pages)), key=lambda i: bm25[i])
        window_indices = sorted({max(0, best_idx - 1), best_idx, min(len(pages) - 1, best_idx + 1)})
        steps = [
            (
                f"#{i + 1} {pages[i].get('user_input', '')[:140]}"
                f" -> {pages[i].get('agent_response', '')[:100]}"
            ).strip(" ->")
            for i in window_indices[:3]
        ]
        bonus = 0.08 if bm25[best_idx] > 0 else 0.0
        return (f"{summary} [Linear] | " + " ; ".join(steps), bonus, {"step_index": best_idx + 1})

    # --- Session-Init L1 Digest & Pre-Compaction Pinned Facts ---

    def build_l1_session_digest(self, *, max_chars: int = 1200) -> str:
        """Compile a static L1 memory digest locked once at onSessionStart (0 KV-cache churn)."""
        rows = self._conn.execute(
            """
            SELECT category, slot, app_scope, content, pinned, use_count, confidence
            FROM ltsm_entries
            ORDER BY pinned DESC, (use_count * 1.0 + confidence) DESC, updated_at_ms DESC
            LIMIT 16
            """
        ).fetchall()
        if not rows:
            return ""

        grouped: dict[str, list[str]] = {"profile": [], "workflow": [], "fact": []}
        for row in rows:
            cat = str(row["category"])
            app = str(row["app_scope"] or "").strip()
            prefix = f"[{app}] " if app else ""
            bullet = f"- {prefix}{str(row['content']).strip()}"
            grouped.setdefault(cat, []).append(bullet)

        sections: list[str] = [
            (
                "FluxMem Persistent Memory (apply naturally; call `memory_recall` for deeper "
                "history or `memory_remember` when durable preferences change):"
            )
        ]
        for cat, title in (
            ("profile", "User Profile & Preferences"),
            ("workflow", "Desktop & App Workflows"),
            ("fact", "Key Project Facts"),
        ):
            items = grouped.get(cat) or []
            if items:
                sections.append(f"[{title}]\n" + "\n".join(items[:5]))

        digest = "\n".join(sections).strip()
        if len(digest) <= max_chars:
            return digest
        return digest[: max_chars - 3].rsplit("\n", 1)[0].strip()

    def build_compaction_pinned_facts(self, *, limit: int = 6) -> list[str]:
        """Supply high-priority active facts during `onBeforeCompact` to guard summary retention."""
        self.flush_stim_to_mtem()
        rows = self._conn.execute(
            """
            SELECT app_scope, content
            FROM ltsm_entries
            ORDER BY pinned DESC, updated_at_ms DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        facts: list[str] = []
        for row in rows:
            app = str(row["app_scope"] or "").strip()
            prefix = f"[{app}] " if app else ""
            facts.append(f"{prefix}{str(row['content']).strip()}"[:180])
        return facts

    # --- UI Snapshot & Export ---

    @staticmethod
    def _compact_structure_index(raw_index: dict[str, Any]) -> dict[str, Any]:
        kind = str(raw_index.get("kind") or "linear")
        if kind == "graph":
            nodes = [
                {"label": str(n.get("label") or ""), "degree": int(n.get("degree") or 0)}
                for n in (raw_index.get("nodes") or [])[:12]
                if isinstance(n, dict)
            ]
            edges = [
                {
                    "source": str(e.get("source") or ""),
                    "target": str(e.get("target") or ""),
                    "weight": int(e.get("weight") or 1),
                }
                for e in (raw_index.get("edges") or [])[:12]
                if isinstance(e, dict)
            ]
            return {"kind": "graph", "nodes": nodes, "edges": edges}
        if kind == "hierarchy":
            branches = [
                {
                    "label": str(b.get("label") or "")[:64],
                    "count": len(b.get("page_ids") or []),
                }
                for b in (raw_index.get("branches") or [])[:8]
                if isinstance(b, dict)
            ]
            return {"kind": "hierarchy", "branches": branches}
        chain = [
            {
                "step": int(c.get("step") or idx + 1),
                "headline": str(c.get("headline") or "")[:48],
            }
            for idx, c in enumerate((raw_index.get("chain") or [])[:10])
            if isinstance(c, dict)
        ]
        return {"kind": "linear", "chain": chain}

    def snapshot(self) -> dict[str, Any]:
        """Build a bounded UI view projection safely under `MAX_PLUGIN_PANEL_DATA_BYTES`."""
        ltsm_rows = self._conn.execute(
            """
            SELECT * FROM ltsm_entries
            ORDER BY pinned DESC, updated_at_ms DESC
            LIMIT 100
            """
        ).fetchall()
        mtem_rows = self._conn.execute(
            """
            SELECT * FROM mtem_episodes
            ORDER BY heat_score DESC, last_visit_ms DESC
            LIMIT 60
            """
        ).fetchall()
        stim_rows = self._conn.execute(
            "SELECT * FROM stim_pages ORDER BY created_at_ms DESC LIMIT 20"
        ).fetchall()

        struct_counts = {"linear": 0, "graph": 0, "hierarchy": 0}
        mtem_list: list[dict[str, Any]] = []
        for row in mtem_rows:
            st = str(row["structure_type"])
            if st in struct_counts:
                struct_counts[st] += 1
            raw_idx = json.loads(row["structure_index_json"])
            mtem_list.append(
                {
                    "episode_id": row["episode_id"],
                    "structure_type": st,
                    "structure_reason": str(row["structure_reason"] or "")[:120],
                    "summary": str(row["summary"] or "")[:240],
                    "keywords": json.loads(row["keywords_json"])[:10],
                    "entities": json.loads(row["entities_json"])[:10],
                    "primary_app": row["primary_app"],
                    "structure_index": (
                        self._compact_structure_index(raw_idx)
                        if isinstance(raw_idx, dict)
                        else {"kind": st}
                    ),
                    "n_visit": row["n_visit"],
                    "l_interaction": row["l_interaction"],
                    "heat_score": row["heat_score"],
                    "promoted_to_ltsm": bool(row["promoted_to_ltsm"]),
                    "last_visit_ms": row["last_visit_ms"],
                }
            )

        ltsm_list: list[dict[str, Any]] = []
        for row in ltsm_rows:
            raw_hist = json.loads(row["revision_history_json"])
            compact_hist = [
                {
                    "previous_content": str(h.get("previous_content") or "")[:160],
                    "revised_at_ms": int(h.get("revised_at_ms") or 0),
                }
                for h in (raw_hist[-4:] if isinstance(raw_hist, list) else [])
                if isinstance(h, dict)
            ]
            ltsm_list.append(
                {
                    "entry_id": row["entry_id"],
                    "category": row["category"],
                    "slot": row["slot"],
                    "app_scope": row["app_scope"],
                    "content": str(row["content"] or "")[:400],
                    "entities": json.loads(row["entities_json"])[:10],
                    "confidence": row["confidence"],
                    "use_count": row["use_count"],
                    "pinned": bool(row["pinned"]),
                    "revision_history": compact_hist,
                    "updated_at_ms": row["updated_at_ms"],
                }
            )

        stim_list = [
            {
                "page_id": row["page_id"],
                "session_id": row["session_id"],
                "user_input": str(row["user_input"] or "")[:280],
                "agent_response": str(row["agent_response"] or "")[:280],
                "foreground_app": row["foreground_app"],
                "entities": json.loads(row["entities_json"])[:8],
                "created_at_ms": row["created_at_ms"],
            }
            for row in stim_rows
        ]

        snap: dict[str, Any] = {
            "stats": {
                "ltsm_count": self._count_table("ltsm_entries"),
                "mtem_count": self._count_table("mtem_episodes"),
                "stim_count": self._count_table("stim_pages"),
                "stim_capacity": self.settings.stim_capacity,
                "bmm_threshold": self.settings.bmm_posterior_threshold,
                "heat_threshold": self.settings.heat_promotion_threshold,
                "auto_recall_mode": self.settings.auto_recall_mode,
                "remote_api_enabled": bool(
                    _validate_outbound_base_url(self.settings.api_base_url)
                    and self.settings.embedding_model
                ),
                "structure_counts": struct_counts,
            },
            "ltsm": ltsm_list,
            "mtem": mtem_list,
            "stim": stim_list,
        }

        # Enforce hard view-projection byte ceiling well below host's 256 KiB cap.
        while len(json.dumps(snap, ensure_ascii=False).encode("utf-8")) > _MAX_SNAPSHOT_JSON_BYTES:
            if stim_list:
                stim_list.pop()
            elif mtem_list:
                mtem_list.pop()
            elif len(ltsm_list) > 10:
                ltsm_list.pop()
            else:
                break
        return snap

    def _count_table(self, table: str) -> int:
        if table not in ("stim_pages", "mtem_episodes", "ltsm_entries"):
            raise ValueError(f"Unknown table: {table}")
        row = self._conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
        return int(row["c"]) if row is not None else 0
