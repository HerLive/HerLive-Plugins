# FluxMem Adaptive Memory

A cross-session cognitive memory plugin for HerLive powered by the **FluxMem** architecture (*Choosing How to Remember: Adaptive Memory Structures for LLM Agents*). It equips HerLive with a three-tier memory hierarchy, conversation-aware structure selection, Beta Mixture Model (`BMM`) probabilistic gating, and KV-cache-safe recall.

## Core Mechanisms

1. **Three-Tier Cognitive Hierarchy (`STIM -> MTEM -> LTSM`)**:
   - **STIM (Short-Term Buffer)**: Stages active non-private dialogue turns alongside foreground desktop app context before batch structure classification.
   - **MTEM (Mid-Term Episodic Memory)**: Dynamically classifies and indexes episodes into **Linear** timeline chains, **Graph** 1-2 hop entity networks, or **Hierarchical** sub-topic trees, ranked by composite Heat Score $H = \alpha N_{\text{visit}} + \beta L_{\text{interaction}} + \gamma e^{-\Delta t / \tau}$.
   - **LTSM (Long-Term Semantic & Procedural Memory)**: Stores durable user profiles, project facts, and app-scoped desktop workflows with automatic **slot-conflict revision** (`MemoryManager` Phase-2 Revision) so updated facts cleanly supersede stale ones.
2. **Beta Mixture Model (`BMM`) Probabilistic Gate**:
   - Fits a two-component Beta Mixture Model via Expectation-Maximization over hybrid dense + bilingual BM25 RRF scores, replacing brittle fixed similarity cutoffs with distribution-aware posterior filtering $P(\text{high} \mid x) \ge \tau_{\text{BMM}}$.
3. **Zero KV-Cache Churn Dual-Channel Recall**:
   - Locks a compact core `LTSM` digest once into `L1` at `onSessionStart`, shields outgoing facts during `onBeforeCompact`, exposes static `memory_recall`, `memory_remember`, and `memory_forget` tools, and injects high-posterior contextual recalls strictly via `wake_policy = "next_turn"` append-only `L2` events.
4. **Zero-Daemon Local Engine + Optional API Upgrade**:
   - Runs 100% locally out of the box on SQLite WAL + deterministic bilingual semantic vectors, with optional OpenAI-compatible remote embedding support (`0600 credentials.yaml` secret isolation) and automatic privacy-window exclusion (`1Password`, banking, etc.).
