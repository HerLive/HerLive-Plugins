# Local Model Presets

A zero-code provider preset pack that adds 6 pre-configured local and edge model endpoints directly into **Settings -> Models**, so you can connect local runtimes or fast inference clouds in seconds.

![Local Model Presets inside Settings -> Models](assets/preview-settings.webp)

## Key Capabilities

- **One-click endpoint setup**: Pre-fills the OpenAI-compatible base URL, starter model ID, `131,072`-token default context window, and provider compatibility flags for each backend.
- **Private local inference**: Connect directly to **Ollama**, **LM Studio**, **Apple Silicon MLX-LM**, or **llama.cpp Server** on your own machine with no API key required.
- **Fast cloud alternatives**: Includes ready-to-use presets for **SiliconFlow** and **Groq Cloud** when you want low-latency remote inference.
- **Live model listing**: Click **Fetch Models** in **Settings -> Models** to pull installed or hosted model IDs directly from the server, or type any model name manually.
- **Zero background overhead**: Declarative configuration only—runs no background process.

## Included Presets

| Provider | Base URL | Starter Model | API Key |
| --- | --- | --- | --- |
| **Ollama (Local)** | `http://127.0.0.1:11434/v1` | `qwen3:8b` | Optional |
| **LM Studio (Local)** | `http://127.0.0.1:1234/v1` | `qwen3-vl-8b-instruct` | Optional |
| **Apple Silicon MLX-LM** | `http://127.0.0.1:8080/v1` | `mlx-community/Qwen3-8B-4bit` | Optional |
| **llama.cpp Server** | `http://127.0.0.1:8081/v1` | `local-model` | Optional |
| **SiliconFlow** | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-VL-72B-Instruct` | Required |
| **Groq Cloud** | `https://api.groq.com/openai/v1` | `meta-llama/llama-4-scout-17b-16e-instruct` | Required |

## Quick Start & Tips

1. Install and enable **Local Model Presets** in **Plugin Marketplace** from the left sidebar.
2. Open **Settings -> Models**, click **+ Add Connection**, and pick any of the 6 presets from the **Provider Preset** dropdown.
3. For local servers (Ollama, LM Studio, MLX-LM, llama.cpp), start your local runtime first and leave **API Key** blank; for SiliconFlow or Groq Cloud, paste your API key.
4. Click **Fetch Models** to verify connectivity and select a vision-capable model if you use live screen collaboration.
