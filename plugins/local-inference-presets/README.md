# Local & Edge Model Presets (`herlive.local-inference-presets`)

Official zero-code HerLive **Provider** plugin contributing 6 ready-to-use `TalkerCompat` presets for local runtimes and fast inference clouds.

## Included Presets

| Preset ID | Display Label | Endpoint | Starter Model | API Key | Key Dialect Flags |
| --- | --- | --- | --- | --- | --- |
| `ollama` | Ollama (Local) | `http://127.0.0.1:11434/v1` | `qwen3:8b` | Optional | `parse_think_tags = true`, `supports_webp = false` |
| `lm_studio` | LM Studio (Local) | `http://127.0.0.1:1234/v1` | `qwen3-vl-8b-instruct` | Optional | `supports_stream_usage = true`, `parse_think_tags = true`, `supports_webp = false` |
| `mlx_lm` | Apple Silicon MLX-LM | `http://127.0.0.1:8080/v1` | `mlx-community/Qwen3-8B-4bit` | Optional | `parse_think_tags = true`, `supports_webp = false` |
| `llama_cpp` | llama.cpp Server | `http://127.0.0.1:8081/v1` | `local-model` | Optional | `supports_stream_usage = true`, `parse_think_tags = true`, `supports_webp = false` |
| `siliconflow` | SiliconFlow | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-VL-72B-Instruct` | Required | `thinking_wire = "thinking_object"`, `supports_parallel_tool_calls = true` |
| `groq` | Groq Cloud | `https://api.groq.com/openai/v1` | `meta-llama/llama-4-scout-17b-16e-instruct` | Required | `supports_stream_usage = true`, `supports_webp = false` |

All presets use `openai_chat`, default to a `131,072`-token context window, and let you fetch live models from `/models` or enter any model ID freely in **Settings -> Models**.

## Validate & Install

```sh
python3 skills/herlive-plugin-dev/scripts/verify_plugin.py plugins/local-inference-presets
```

Install from **Settings -> Plugins -> Discover** or copy `plugins/local-inference-presets` into `<DataDir>/plugins/herlive.local-inference-presets/`, enable the plugin, and pick any preset in **Settings -> Models**.
