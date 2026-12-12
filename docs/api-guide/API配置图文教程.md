# FireFlyCCW 模型 API 零基础图文配置教程

> 本目录包含 **5 张发群专用高清教程图**（1080px 宽，建议在 QQ / 微信群勾选「原图」依次发送或上传至群相册/群精华）以及下方可直接复制的配套文字。

---

## 教程 1 / 5：1 分钟看懂 API & 常见平台地址速查

![原理与常用API地址速查表](./01-原理与常用API地址速查表.png)

**常用 API 地址纯文本（方便群友直接复制）：**
- 硅基流动 SiliconFlow（国内直连 / 新手首选）：`https://api.siliconflow.cn/v1`（协议：`OpenAI 兼容`）
- 智谱 BigModel（国内直连 / 有免费聊天和免费看图）：`https://open.bigmodel.cn/api/paas/v4`（协议：`OpenAI 兼容`）
- 阿里云百炼 / 通义千问（国内直连 / 看屏幕陪打游戏强推）：`https://dashscope.aliyuncs.com/compatible-mode/v1`（协议：`OpenAI 兼容`）
- DeepSeek 官方（国内直连 / 聊天写作高性价比）：`https://api.deepseek.com/v1`（协议：`OpenAI 兼容`）
- 火山方舟 / 豆包（国内直连）：`https://ark.cn-beijing.volces.com/api/v3`（协议：`OpenAI 兼容`）
- 月之暗面 Kimi（国内直连）：`https://api.moonshot.cn/v1`（协议：`OpenAI 兼容`）
- Google Gemini（需外网 / 有免费额度）：`https://generativelanguage.googleapis.com/v1beta/openai`（协议：`OpenAI 兼容`）
- OpenRouter（需外网 / 海外聚合）：`https://openrouter.ai/api/v1`（协议：`OpenAI 兼容`）
- OpenAI 官方（需外网）：`https://api.openai.com/v1`（协议：`OpenAI 兼容`）
- Anthropic Claude 官方（需外网）：`https://api.anthropic.com`（协议：**`Anthropic`**）
- 本地 Ollama / LM Studio（免联网免费）：`http://127.0.0.1:11434/v1` / `http://127.0.0.1:1234/v1`（协议：`OpenAI 兼容`，密钥随便填 `ollama`）

> ⚠️ 避坑提醒：API 地址末尾**千万不要**多填 `/chat/completions`、`/messages` 或 `/models`！

---

## 教程 2 / 5：各大平台如何获取 API Key（密钥）

![各大平台获取API密钥手把手教程](./02-各大平台获取API密钥手把手教程.png)

- **硅基流动**：https://cloud.siliconflow.cn → 左侧「API 密钥」→「新建 API 密钥」→ 复制 `sk-...`
- **智谱免费**：https://open.bigmodel.cn →「API Keys」→「添加新的 API Key」→ 复制密钥（免费模型：`glm-4-flash` 聊天 / `glm-4v-flash` 看图）
- **阿里云百炼**：https://bailian.console.aliyun.com →「密钥管理 → API-KEY」→「创建我的 API-KEY」→ 复制 `sk-...`
- **DeepSeek 官方**：https://platform.deepseek.com → 先充值 →「API keys → 创建 API key」→ 立刻复制保存

---

## 教程 3 / 5：在 FireFlyCCW 中添加提供商并填写保存

![FireFlyCCW添加API与填写密钥](./03-FireFlyCCW添加API与填写密钥.png)

1. 双击桌面流萤打开对话窗口 → 点左下角 **「设置」→「模型服务」** → 点右上角 **「+ 添加提供商」**。
2. 填好 **名称**、**接口协议**（95% 选 `OpenAI 兼容`）、**API 地址**、**API 密钥**。
3. 点左下角 **「测试连接」** 看到绿色成功提示，最后点右下角 **「保存」**。

---

## 教程 4 / 5：刷新模型列表、选模型 & 开启看屏幕陪打游戏

![刷新模型列表与开启看屏幕陪看](./04-刷新模型列表与开启看屏幕陪看.png)

1. 展开 **「模型分配与上下文」** → 点 **「选择模型」** → 点右下角 **「刷新列表」** 自动拉取该账号下全部可用模型。
2. 若个别平台刷不出模型列表，可直接在顶部搜索框**手动粘贴模型 ID**，点下方 **「使用输入的模型 ID」** 即可。
3. 想让流萤 **看屏幕 / 实时陪看打游戏**：打开 **「设置 → 桌面角色 → 互动模型」**，选一个支持看图的视觉模型（如 `Qwen/Qwen2.5-VL-72B-Instruct`、`qwen-vl-plus`、`glm-4v-flash`、`gemini-2.5-flash`），玩游戏时记得取消勾选「全屏免打扰」并将游戏设为「无边框窗口」。

---

## 教程 5 / 5：新手常见报错 10 秒排雷 & 抄作业组合

![新手常见报错10秒排雷卡](./05-新手常见报错10秒排雷卡.png)

---

## 附：可直接复制发群的精简配文

```text
✨【FireFlyCCW 流萤模型 API 零基础保姆级图文教程】✨
不知道 API 怎么填、Key 在哪领、怎么刷新模型和开启看屏幕陪看？按顺序看这 5 张图，3 分钟搞定！

📌 常用 API 地址（直接复制，不要多加 /chat/completions）：
• 硅基流动（新手推荐，聊天+看屏一站配齐）：https://api.siliconflow.cn/v1
• 智谱 BigModel（有免费聊天 glm-4-flash + 免费看屏 glm-4v-flash）：https://open.bigmodel.cn/api/paas/v4
• 阿里云百炼（看屏/打游戏强推 qwen-vl-plus）：https://dashscope.aliyuncs.com/compatible-mode/v1
• DeepSeek 官方（纯文本聊天高性价比）：https://api.deepseek.com/v1
• 火山方舟（豆包）：https://ark.cn-beijing.volces.com/api/v3
• Google Gemini（需外网）：https://generativelanguage.googleapis.com/v1beta/openai

⚠️ 提醒：API 密钥相当于钱包密码，请妥善保管不要把完整 Key 截图发群里～
```
