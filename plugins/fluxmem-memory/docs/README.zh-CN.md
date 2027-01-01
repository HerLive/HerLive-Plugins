# FluxMem 长期记忆

基于 **FluxMem**（*Choosing How to Remember: Adaptive Memory Structures for LLM Agents*）自适应记忆架构构建的 HerLive 跨会话认知记忆插件，融合三层记忆层级、多结构动态路由、Beta 混合模型（`BMM`）概率门控与零 KV 缓存破坏的双通道召回。

## 核心机制

1. **三层认知记忆架构（`STIM -> MTEM -> LTSM`）**：
   - **短期缓冲（`STIM`）**：实时暂存非隐私窗口下的对话轮次与前台应用上下文，满页或会话结束时成批归档。
   - **中期自适应情景记忆（`MTEM`）**：根据实体密度、关系指示词、话题跃迁与步骤特征，自动为每个情景簇选择 **`Linear` 线性时间链**、**`Graph` 1-2 跳实体关系图** 或 **`Hierarchy` 主题-子话题树**，并按复合热度分 $H = \alpha N_{\text{visit}} + \beta L_{\text{interaction}} + \gamma e^{-\Delta t / \tau}$ 驱动晋升。
   - **长期语义与桌面习惯记忆（`LTSM`）**：沉淀个人偏好画像、项目事实与特定应用的桌面操作习惯，内置**槽位冲突自动修订（Slot Revision）**——当分支、服务器地址或偏好变更时自动覆盖旧值并保留修订轨迹。
2. **BMM 双分量概率分布门控**：
   - 对中英双语 `BM25 + 稠密语义向量` 的混合 RRF 得分拟合双分量 Beta 混合模型（EM 迭代），以自适应后验概率 $P(\text{high} \mid x) \ge \tau_{\text{BMM}}$ 替代僵化的固定阈值，有效滤除长程噪声。
3. **零 KV-Cache 破坏的混合双通道注入**：
   - `onSessionStart` 首轮一次性将核心 `LTSM` 画像锁入 `L1`；`onBeforeCompact` 在上下文压缩前兜底抢救关键事实；运行期同时提供 `memory_recall` / `memory_remember` / `memory_forget` 静态工具，以及切应用/换话题时基于高后验门控的 `next_turn` 只追加静默召回（0 额外唤醒、不改写冻结前缀）。
4. **本地零配置开箱即用 + 隐私窗口自动豁免**：
   - 默认基于内置 SQLite WAL 与本地中英语义向量毫秒级离线运行（无需额外部署向量数据库），同时支持在设置中选配任意 OpenAI 兼容 Embedding 接口（密钥隔离存入 `0600 credentials.yaml`），遇到 `1Password`、网银支付等敏感窗口自动跳过采集。
