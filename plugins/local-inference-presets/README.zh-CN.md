# 本地与边缘推理预设

开箱即用的模型服务商预设包：启用后直接在 **设置 -> 模型与服务** 中新增 6 个常用本地推理与高速云端模板，免去手动填写接口地址与兼容参数的麻烦。

![设置 -> 模型与服务中的本地与边缘推理预设模板](assets/preview-settings.webp)

## 核心能力

- **一键套用服务商配置**：自动预填 OpenAI 兼容 Base URL、默认推荐模型、`131,072` 上下文窗口以及适配各后端的推理标签兼容参数。
- **本机离线推理直连**：原生支持 **Ollama**、**LM Studio**、**Apple Silicon MLX-LM** 与 **llama.cpp Server**，本机服务无需填写 API Key。
- **高速云端补充**：内置 **SiliconFlow（硅基流动）** 与 **Groq Cloud** 预设，适合需要低延迟云端模型时快速切换。
- **动态拉取模型列表**：点击 **拉取模型列表** 即可实时获取当前服务已加载的模型，也可自由输入任意模型 ID。
- **零后台进程开销**：纯声明式配置插件，不启动额外后台进程。

## 内置 6 套预设

| 服务商模板 | 默认接口地址 | 默认起始模型 | API Key |
| --- | --- | --- | --- |
| **Ollama (Local)** | `http://127.0.0.1:11434/v1` | `qwen3:8b` | 本机可留空 |
| **LM Studio (Local)** | `http://127.0.0.1:1234/v1` | `qwen3-vl-8b-instruct` | 本机可留空 |
| **Apple Silicon MLX-LM** | `http://127.0.0.1:8080/v1` | `mlx-community/Qwen3-8B-4bit` | 本机可留空 |
| **llama.cpp Server** | `http://127.0.0.1:8081/v1` | `local-model` | 本机可留空 |
| **SiliconFlow** | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-VL-72B-Instruct` | 需要填写 |
| **Groq Cloud** | `https://api.groq.com/openai/v1` | `meta-llama/llama-4-scout-17b-16e-instruct` | 需要填写 |

## 快速上手与使用建议

1. 在 **设置 -> 插件** 中安装并启用 **本地与边缘推理预设**。
2. 前往 **设置 -> 模型与服务 -> 添加模型服务商**，在 **服务商模板** 下拉框中直接选择所需后端。
3. 使用本机推理服务（Ollama、LM Studio、MLX-LM、llama.cpp）时，请先启动对应服务并将 **API Key** 留空；使用 SiliconFlow 或 Groq Cloud 时填入你的密钥。
4. 点击 **拉取模型列表** 确认连通性；如需配合实时看屏协作，建议选择支持视觉输入的多模态模型。
