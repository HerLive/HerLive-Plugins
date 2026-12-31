# 浏览器 CDP 协作面

通过 **Chrome DevTools Protocol (CDP)** 直连 Chrome、Chromium、Edge 或 Brave 标签页，让 HerLive 在后台获取真实页面截图并完成点击、输入、滚动、跳转与标签切换——全程不移动本机鼠标，也不抢占你的键盘焦点。

![设置 -> 桌面协作中的浏览器 CDP 协作面配置](assets/preview-settings.webp)

## 核心能力

- **后台静默操控浏览器**：直接通过 CDP 协议与目标标签页通信，你在其他窗口正常打字或工作时，HerLive 仍可在后台持续查看和操作网页。
- **完整网页交互能力**：支持真实视口截图、识别页面可交互元素、左/右键点击、双击与悬停、输入文本、组合快捷键、滚轮滚动、拖拽、地址跳转以及多标签切换。
- **灵活定位目标标签页**：留空过滤条件时自动连接首个常规网页标签；也可通过 **目标标签页过滤** 输入 URL 或标题关键词锁定特定页面。
- **视口与画质可调**：可在 **设置 -> 桌面协作** 中自由调整 CDP 地址、端口、后备视口宽高及截图 JPEG 质量。

## 快速上手与使用建议

1. 使用远程调试参数启动 Chrome / Chromium（如果本机已打开常规 Chrome，请搭配独立的 `--user-data-dir` 参数）：

   ```sh
   # macOS
   open -na "Google Chrome" --args --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-cdp

   # Linux
   google-chrome --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-cdp

   # Windows (PowerShell)
   Start-Process chrome.exe "--remote-debugging-port=9222 --user-data-dir=$env:TEMP\chrome-cdp"
   ```

2. 在启动的调试浏览器窗口中打开需要协作的网页。
3. 在 **设置 -> 插件** 中启用 **浏览器 CDP 协作面**，然后前往 **设置 -> 桌面协作**，将 **协作表面** 切换为 **浏览器 CDP 标签页**。
4. 若使用默认 `9222` 端口，无需修改主机和端口即可生效；若同时开了多个网页，建议填写 **目标标签页过滤**（如 `github.com` 或文档标题关键词）精准绑定。
