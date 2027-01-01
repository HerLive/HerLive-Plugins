# Personal Dictionary

Personal speech vocabulary and phonetic correction plugin for **HerLive**. It keeps domain jargon, teammate names, product brands, and spoken shorthands accurate in real-time voice conversations without touching raw audio or leaving your device.

## Key Capabilities

- **Dual-Stage Accuracy**: Combines pre-ASR dynamic hotword biasing (prioritized by pinned status and active foreground app, merged with live page hotwords) and sub-millisecond post-ASR phonetic & fuzzy-pinyin rewriting on the active turn tail.
- **Anti-False-Positive Blacklists (`~~~`)**: Declare protected phrases such as `傅平 | 胡平 ~~~ 扶贫办 | 脱贫` so legitimate words containing homophones are never mis-rewritten.
- **App-Scoped Vocabularies & Spoken Snippets**: Scope technical terms to specific foreground apps (such as `Cursor`, `VS Code`, or `Chrome`) and expand spoken triggers into frequently typed text snippets.
- **Privacy-Safe Auto-Learn**: Passively detects candidate hotwords from your spoken self-corrections and phonetic matches against visible screen entities, surfacing a badge in the top-right **Quick Hotwords** drawer for one-click approval.
- **Dual Workspace Entry Points**: Manage your full lexicon, bulk import/export (`target | alias ~~~ blacklist` or JSON), and test sentences in the left-sidebar **Dictionary** full-stage view, or add/approve terms mid-call from the top-right **Quick Hotwords** companion drawer.

## Quick Start

1. Install and enable **Personal Dictionary** in **Plugin Marketplace** from the left sidebar.
2. Adjust **Phonetic & Fuzzy-Pinyin Correction**, **Auto-Learn Mode**, and **Auto-Add Hit Threshold** under **Plugin Marketplace -> Personal Dictionary -> Settings**.
3. Open **Dictionary** in the left navigation bar to manage terms, import vocabularies, or run live phonetic dry-runs, or click **Quick Hotwords** in the workspace header during a call to add terms and approve learned candidates.
