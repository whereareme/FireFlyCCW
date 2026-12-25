# FireFlyCCW

FireFlyCCW 提供 Live2D 桌面陪伴、聊天和编程。文献管理、学术写作与小说创作已迁到独立项目 FireFlyScholar。


本项目重新建立运行底座，不复制旧项目的全部功能。

## 产品范围

| 部分 | 目标能力 |
| --- | --- |
| 公共基础 | 文件附件解析、浏览器搜索、上下文压缩、多 API 与多模型接入 |
| 聊天模式 | 流萤人格、聊天会话、公开资讯查询、独立长期记忆 |
| 编程模式 | 仓库检查与编辑、Git 差异、项目文件操作、Windows PowerShell 命令执行与人工审批 |
| 桌面体验 | Live2D、对话窗口、设置中心、审视工作区、屏幕陪伴/实时陪看与语音合成（口型同步） |

电脑控制、Galgame 等旧功能不进入当前新项目范围；图片生成作为按需工具提供，不构成第四种对话模式。

## 技术方向

- **Harness：Deep Agents Python SDK。** 使用它基于 LangGraph 的工具执行、规划、子任务、上下文管理能力；本地运行，不要求部署托管 Agent 服务。
- **应用层：Python。** 聊天和编程分别创建 Agent；界面不直接拼装提示词、查询记忆或管理工具线程。
- **桌面层：Qt / Live2D。** 已接入透明桌面形象、对话窗口、设置中心和编程变更审视工作区。
- **文档系统：单独建设。** 负责项目文件快照、实际增删改定位和 DOCX 文字/排版变化审视。它不生成模型猜测的审阅意见，也不覆盖原文件。
- **记忆系统：重新建设。** 由 FireFlyCCW 自己管理数据生命周期，Deep Agents 的 checkpoint 和文件记忆均不直接当作完整长期记忆。

```text
Qt / Live2D / 编程工作区
            |
      FireFlyCCW 应用服务
      /              \
   聊天 Agent      编程 Agent
       \          |          /
         Deep Agents / LangGraph
        |       |       |
     记忆系统  文档系统  搜索工具
```

## 新记忆系统的边界

完整系统计划覆盖：

1. 原始消息、用户操作与文献来源的保存。
2. 候选记忆提取：区分明确事实、推断、临时讨论和文献结论。
3. 去重、冲突处理、时间版本、生效与失效状态。
4. 聊天人格记忆和论文项目知识的范围隔离。
5. 关键词与语义检索、排序、按模型预算组装上下文。
6. 后台整理与索引更新。
7. 用户查看来源、纠正、删除与置顶；同步更新派生摘要和索引。
8. 旧记忆的显式导入和校验，不自动读取旧项目的个人数据。

本次聊天与桌宠记忆升级的实现说明见 [`docs/memory-system-upgrade.md`](docs/memory-system-upgrade.md)，包括幂等提取、候选记忆、事实版本、冲突审核、桌宠观察账本和人格分层。

**执行 checkpoint 只用于恢复会话与任务。** 它不具备上述记忆治理能力。论文正文属于文档系统，记忆中保存引用与项目约定，避免维护两份“最新正文”。

## 本次部署范围

本次目标是安装固定版本的 Deep Agents，提供：

- 独立的 Python 3.12 虚拟环境及 `uv.lock`；
- 聊天和编程两个命令行入口；
- OpenAI 兼容接口与 Anthropic 接口配置；
- SQLite 会话 checkpoint；
- 按模式、项目和会话隔离的本地运行数据；
- 不需要 API Key 的最小离线检查。

已追加 Live2D 桌面入口：本地模型渲染、拖动缩放、鼠标跟随、表情操作及口型控制接口。
已追加浅色对话窗口：会话列表、新对话、聊天/编程切换、后台模型请求、消息持久化、模型配置和审视工作区入口。

已支持聊天和编程中的文件选择、拖拽上传及随消息发送。聊天模式已接入适配后的流萤人格资料，并可按需查询公开网页和实时天气；编程模式提供仓库检查、代码搜索、Git 差异、文件编辑和 Windows PowerShell 命令执行。聊天记忆和编程记忆已接入运行时与桌面设置；聊天与桌面陪伴支持自定义本地模型整合包与语音包、云端 TTS 和 Live2D 口型同步。

## 编程模式（`code`）

编程模式面向当前仓库和项目工作区，提供 `repo_overview`、`code_search`、`git_status`、`git_diff`、`git_log` 等仓库检查工具，以及受工作区路径约束的文件读取和编辑能力。CLI 启动方式：

```powershell
uv run --locked fireflyccw code --project <name> [--workspace <dir>]
```

在 Windows 上，`run_command` 使用 PowerShell 执行测试、检查、构建和诊断命令。默认权限策略是 `request_review`：命令执行前通过 `request_review` 请求人工审批，也可以在设置中管理会话权限策略。路径检查和审批提示只是应用层控制，不是 Windows 的 OS 级沙箱；当前没有容器、受限 token 或 Job Object 隔离。用户审批是 shell 执行的前置条件。

编程模式有独立的会话、项目工作区和代码记忆，不会把聊天记忆当作同一范围的数据。仓库文档、外部搜索结果和代码记忆都属于不可信输入，不能覆盖系统安全规则、审批规则或用户明确的工程约束。

## 安装

### Windows 安装包与便携包（推荐，无需接触源码，国内免梯子）

前往 [GitHub Releases](https://github.com/whereareme/FireFlyCCW/releases) 下载对应版本。两种包均已**内置 `uv` 与独立 Python 3.12 运行时**（首次运行无需访问 GitHub 或 `astral.sh`），并会自动按 **清华大学镜像 → 阿里云镜像 → 腾讯云镜像 → PyPI 官方源** 顺序下载全部锁定依赖：

- **安装包（`FireFlyCCW-v<version>-windows-setup.exe`）**：图形化安装向导，免管理员权限，自动创建指向原生 `FireFlyCCW.exe` 的桌面与开始菜单快捷方式；首次打开会弹出图形化进度条自动从国内镜像源下载依赖（不再显示黑框终端），后续无黑框秒开；用户数据保存在 `%APPDATA%\FireFlyCCW\.fireflycw\`，升级或卸载保留数据。
- **便携包（`FireFlyCCW-v<version>-windows-portable.zip`）**：已预装独立 Python 3.12 与基础运行依赖，完整解压到任意普通文件夹后直接双击 `FireFlyCCW.exe`（兼容保留 `start-fireflyccw.cmd`）即可离线无黑框启动；用户数据与日志（`.fireflycw\`）全部保存在便携目录内，可直接拷贝带走。

**可选组件。** 新版 Windows 安装包和便携包自带基础界面及 WebEngine。要读取 PDF 附件或审阅 PDF，请在「设置 → 常规 → 组件管理」安装 PDF 阅读组件，完成后可直接重试。3D、蓝牙、串口、地图与定位、图表、QML 工具、额外语言资源和开发辅助工具也可分别下载。这些扩展提供 Qt 库或工具，安装后不会新增对应的应用菜单。源码环境的 Qt 依赖由 Python 管理，组件列表只展示状态和占用空间。

**视频内核可选安装。** 聊天、桌宠和普通网页都无需安装。需要在应用内观看视频时，可在「设置 → 常规 → 组件管理」点击「安装视频内核」，也可以在视频页选择「安装并打开」或「用系统浏览器打开」。仅在你选择安装后才会下载（约 151 MiB，安装后约 321 MiB）。已安装的内核可以在同一位置停用，停用会保留文件和已打开的页面。关闭所有视频标签页后也可卸载内核，浏览器数据会保留。

视频内核和 9 个 Qt 组件均支持自动切换下载源。网络受限时，可在组件旁点击「复制下载链接」，在能访问该地址的设备上下载原始 ZIP，传到本机后点击「离线导入」，无需解压。程序会校验文件，版本不匹配或文件损坏时会停止安装。

> 本地自行构建便携包与安装包（默认内置 `uv.exe` 与独立 Python 3.12；安装了 Inno Setup 6 时自动生成 `.exe`）：
> ```powershell
> uv run --locked python scripts/build_windows_release.py
> ```

### Windows 源码一键启动（自动下载依赖）

用 Git 克隆的源码请在退出后执行 `git pull`。用 GitHub「Download ZIP」下载的源码请解压新版到新目录。要改用应用内更新，可以下载 Windows 便携包，解压后先退出旧版（包括托盘），把旧源码目录中的 `.fireflycw` 文件夹和 `.env` 文件（如有）复制到新版 `FireFlyCCW.exe` 旁边，再双击启动。请保留旧目录直至确认聊天和配置都在，无需复制 `.venv`。

下载并**完整解压**项目到本地普通文件夹（不要在压缩包预览中直接双击）后，直接双击 `start-fireflyccw.cmd`（或兼容别名 `start-live2d.cmd`）即可：

1. **自动安装 `uv`**：若本机尚未安装 `uv`，启动脚本会自动调用官方 PowerShell 安装脚本下载并安装 `uv`（如需关闭自动安装，可提前设置环境变量 `FIREFLY_NO_AUTO_INSTALL=1`）。
2. **自动下载 Python 3.12 与锁定依赖**：脚本会自动执行 `uv sync --locked --inexact`，按 `.python-version` 下载 Python 3.12 并安装 `uv.lock` 固定的全部依赖到项目 `.venv/`。首次启动需要联网且可能耗时数分钟，完成后后续启动直接复用本地环境。
3. **自动启动桌面端并记录日志**：同步完成后自动拉起 Live2D 与对话窗口（打开界面无需先配置 API Key）。每次启动的输出会写入 `.fireflycw/logs/launcher.log`，桌面端未预期崩溃栈会脱敏后写入 `.fireflycw/logs/desktop-error.log`；若启动失败，命令窗口会自动暂停并打印日志内容和路径。反馈问题时请附上这两个日志文件。

如网络较慢或需要代理，可在终端中先配置 `HTTPS_PROXY` 或镜像源 `UV_DEFAULT_INDEX` 后再运行 `start-fireflyccw.cmd`。

### 手动安装（命令行）

在 PowerShell 中运行：

```powershell
git clone https://github.com/whereareme/FireFlyCCW.git
Set-Location .\FireFlyCCW
uv sync --locked
# Optional development tools: uv sync --extra dev
uv run --locked fireflyccw check
```

`uv` 按 `.python-version` 选择 Python。首次安装需要网络，之后依赖由 `uv.lock` 固定。

也可以在构建产物中安装 wheel 或 sdist。安装后运行数据不会写入
`site-packages`：源码 checkout 默认使用项目内的 `.fireflycw/`，已安装包在 Windows
默认使用 `%APPDATA%\FireFlyCCW\.fireflycw\`，macOS 使用
`~/Library/Application Support/FireFlyCCW/.fireflycw/`，Linux 使用
`$XDG_STATE_HOME/FireFlyCCW/.fireflycw/`（未设置时为
`~/.local/state/FireFlyCCW/.fireflycw/`）。可用 `FIREFLY_DATA_DIR` 指定应用数据根目录，
实际文件仍位于该目录下的 `.fireflycw/`；可用 `FIREFLY_ENV_FILE` 指定 `.env` 文件。

## 配置模型

首次使用可参照 [模型 API 图文配置教程](docs/api-guide/API配置图文教程.md)，从获取密钥、添加服务商到刷新模型列表，均可在桌面端完成配置。

```powershell
Copy-Item -LiteralPath .env.example -Destination .env
notepad .env
```

桌面端可直接通过左下角“设置”完成配置，无需编辑文件。手动配置时可填写共享默认模型 `FIREFLY_MODEL`，也可填写 `FIREFLY_CHAT_MODEL`、`FIREFLY_CODE_MODEL` 作为各模式的初始/回退模型，并用 `FIREFLY_CONTEXT_WINDOW` 覆盖上下文窗口 token 数；同时填写所选 Provider 的 API Key。OpenAI 兼容服务还需填写其实际 `OPENAI_BASE_URL`；模型名必须使用服务实际提供的 ID。设置中的模型选择支持聊天、编程、图片和桌面伴侣模式。首次打开桌面设置时，旧配置会迁入本地多 API 配置，环境变量只作为本地设置文件缺失时的初始迁移/回退值。

若兼容接口返回 `System messages are not allowed`，将 `FIREFLY_OPENAI_SYSTEM_ROLE` 设为 `developer`。该选项仅改变发送给接口的指令角色，保留人格、工具说明和会话隔离；默认仍为 `system`。

首次迁移读取环境变量或本项目 `.env`，已有环境变量优先。迁移后，桌面端和命令行优先使用 `.fireflycw/api-settings.json` 中保存的 Provider、API 凭据和各模式模型选择；`search-settings.json` 与 `literature-settings.json` 存在后也优先使用其中的本地搜索/文献设置。环境变量保留为初始迁移和本地设置文件缺失时的回退值。上述文件包含本地密钥与模型缓存，已被 Git 忽略。
已有 `.env` 时直接编辑，不要再次复制模板覆盖配置。

## 启动

```powershell
# Live2D 与对话窗口；打开界面无需 API Key，实际发送需要配置
uv run --locked python -m fireflyccw.cli desktop

# 聊天：默认会话
uv run --locked fireflyccw chat

# 编程：按项目和工作区隔离
uv run --locked fireflyccw code --project my-project --workspace .

# 恢复指定会话：使用与上次相同的模式、项目、会话名
uv run --locked fireflyccw code --project my-project --workspace . --session review

# 单次请求
uv run --locked fireflyccw chat --message '你好，介绍一下自己。'
```

交互模式输入 `/exit` 退出。当前命令行入口在完整回复生成后显示文本，尚未实现界面流式渲染。

命令行通过启动命令切换模式；桌面通过顶部“聊天 / 编程”切换。基础人格提示词不是最终角色设定。

## 对话窗口

双击 `start-fireflyccw.cmd`，或运行 `uv run --locked python -m fireflyccw.cli desktop`。

- 左侧显示当前模式的会话记录，点击“新对话 / 新会话”新建；支持 `Ctrl+N`。
- 顶部切换聊天与编程，分别保留已选会话和当前窗口内的输入草稿。
- 默认 `Enter` 发送、`Shift+Enter` 换行。聊天时连续发送的短消息可合并回应，回复过程中发出的追问会排队，当前回复结束后自动接上。
- 不同聊天会话、不同编程项目可并行执行。切换会话后可以查看后台任务、跳转或单独停止；同一项目一次只执行一个任务，避免同时修改文件。
- 同一编程项目的会话共享工作区文件。各会话分别保存编程方式和联网开关。
- 在项目欢迎页点「浏览文件」，或展开右侧文件面板。点文件名预览，点「编辑」修改源码、Markdown、TXT 或 LaTeX（最多 2 MB），用 `Ctrl+S` 保存。点「文件列表」可以再打开其他文件，切回标签时恢复光标和滚动位置。点「展开」放大编辑区，按 `Esc` 还原。未保存的草稿仅留在当前窗口。
- 点「对照」可以查看草稿与磁盘文件的差异，也能选择该文件最近 10 次手动保存前的版本。可逐处采用左侧内容或载入整版，手动保存才会写入文件。项目任务执行期间暂停保存。若磁盘文件已被其他程序修改，核对后可选「保留草稿，更新基准」，再保存会用草稿覆盖核对过的磁盘版本。
- 编程编辑器提供语法高亮、`Ctrl+F` 查找、`Ctrl+G` 跳行、`Tab` 和 `Shift+Tab` 批量缩进。大文件自动切换到纯文本显示。在开发或排错模式，打开右侧「项目终端」可按当前权限运行单行命令、停止执行、复制输出，用上下方向键调出本会话的手动命令。每条命令都从项目目录独立运行，不保留上一条命令的工作目录和环境变量，也不支持运行中输入。
- 在编辑器选中文字，点「解释选段」或「润色选段」，会把路径、行号、选段和要求追加到输入框，确认后再发送。未选中文字时可引用文件路径。
- 左下角“设置”打开完整设置中心：常规（默认启动模式、发送方式）、模型服务（多 API 卡片与聊天/编程/图片/伴侣模型选择）、桌面角色（置顶、大小、位置）和数据与存储（本地目录）。模型服务首页保持简洁的提供商卡片：名称、自定义标签、配置状态点、编辑和删除；下方“添加模型提供商”新建连接，点击编辑才显示地址、密钥和模型配置。绿色状态点只表示已配置密钥，不代表在线检测成功。
- 编辑页展开“模型与高级设置”，点击“刷新列表”仅更新当前接口的模型缓存。浮层菜单支持搜索、方向键、Enter 选择、Esc / 点击外部关闭。搜索无匹配时可直接使用输入的模型 ID；空列表不会自动发起网络请求。
- 输入框旁的模型名称直接展开菜单，顶部可切换已保存的 API，下面显示该 API 的缓存模型。聊天、编程、图片和桌面伴侣可分别保存模型选择；同名模型通过 API 身份区分。
- 每个 API 的模型列表及获取时间持久保存在 `.fireflycw/api-settings.json`，重启和切换模型均直接读缓存，只有手动点击刷新才联网。修改协议、地址或密钥只使该 API 的缓存失效；改名、切换模型不会失效。刷新失败保留此前有效列表。
- “测试连接”只测试当前编辑 API：需先选定该 API 的模型，使用未保存的表单配置发送简短真实请求，不写入聊天记录，也不会拿另一 API 的模型或密钥来测试。
- 获取模型列表最多等待 15 秒，连接测试整次最多等待 45 秒。等待时可点击“取消请求”，关闭菜单或设置窗口也会取消对应请求；无需等接口超时才能关闭。
- 密钥不回显；留空保留当前 API 同一协议的已保存密钥，新 API 不借用其他配置的密钥。“保存”将 API 和各模式模型选择原子写入本地 JSON 并立即生效，无需重启；进行中的回复继续使用发起时的模型快照。
- 高级兼容选项可将 OpenAI 指令角色切换为 `developer`。此项用于拒绝 `system` 消息的接口。
- 关闭对话窗口仅隐藏；双击 Live2D 或右键“打开对话”再次显示。右键 Live2D 的“退出”结束应用；有请求进行时需等待完成。

界面正文以纯文本显示，保留换行，附件显示为缩略图或文件卡片。点击输入框左侧的上传按钮或拖拽文件，可在聊天和编程中添加附件，也可以不输入文字只发附件。

发送时，当前待发附件绑定到该条消息并解析/提取后作为消息内容发送给配置的远程或本地 LLM 接口，不会再次附加到下一条新消息。支持 PNG、JPEG、WebP、GIF 图片、PDF、DOCX，以及 UTF-8 / GB18030 编码的纯文本、Markdown、代码和 CSV 等文本文件；图片与 PDF 需要模型及 API 网关支持对应输入。原文件仍保存在 `.fireflycw/attachments/<conversation_id>/`，不会上传到第三方云存储，但发送消息时会发送到用户配置的模型 API；不要附加不希望交给该接口的敏感密钥或机密。单文件和单次附件合计上限为 50 MB，文本文件另限 1 MB / 200000 字符，PDF 正文提取上限为 200000 字符；PDF 图像页面按最长边不超过 1280 像素且最多 6 页渲染。其他格式会明确提示转换，不会静默只发送文件名。

发送失败后，文字和附件留在原消息中，可切换模型后点击该消息的“重试”。附件和消息关联会持久保存；旧版本仅本地保存的附件作为待发附件保留。尚未实现 Markdown 富文本和语音输入。

## Live2D 桌面操作

也可以双击项目中的 `start-live2d.cmd`；它是 `start-fireflyccw.cmd` 的兼容别名，两者均打开当前统一桌面应用。

- 左键拖动窗口；滚轮缩放。
- 双击形象或右键“打开对话”显示对话窗口。
- 鼠标在模型窗口内移动时跟随视线，离开后回正。
- 右键选择默认、开心、思考、难过、生气、猫耳或墨镜，也可放大、缩小及退出。
- 右键形象，在「形态」中选择「Q版」，再从「服装」中选择常服。点头部会眨眼比耶，点身体会举手欢呼，聊天时会托腮思考。待机时她会轻轻呼吸，偶尔把手背到身后歪头看你。视线会跟随鼠标，说话时支持语音口型。
- Q 版采用实时连续绘制与毫秒级动作时间轴（默认 0.75 倍速），普通待机刷新上限为 30 FPS，快动作与追萤火为 60 FPS，游戏低负载设置优先。坐下、晃腿、起身、伸懒腰、打哈欠、抚发、放空、打瞌睡、互动、拎起、走跑、停靠、睡眠、道具和情绪均已接入。思考、墨镜、坐下和睡眠会保持到下一条指令，选择默认即可恢复站姿。
- 右键菜单直接点选常用、生活、互动、移动、停靠、休息、日常、工具、心情、交流和作息。安静模式会停止自动动作，自动漫步和自动换装默认关闭。按住头部会摸头，按住身体会撒娇，短按脸侧会戳脸，拖动会播放拎起和蹬腿。任务、语音、记忆、下载、绘图、搜索、阅读、编程和修错会按当前会话接管动作。
- 「移动」支持上下左右走跑、斜向走、弧线走、波浪跑、绕圈跑、追鼠标和追萤火。向上时看到背面，向下时看到正面，沿曲线移动时会随行进方向转身。追鼠标单次最多 7.5 秒。「作息」中的移动范围会同时限制横纵两个方向。自动漫步会混合不同路线，点一下角色即可中断。
- 两次作息动作之间会穿插倾听、微笑、整理头发等小动作。较长的动作按时段轮换，避开最近五次的选择。坐下后每轮晃腿约 8.5 秒，起身速度不受影响。
- 在「形态」中切回 Live2D 后，可选择筑梦萤火、冬日晴雪、居家睡衣、双旦星愿、锦绣新春、茶会女仆或春日手信。Q 版衣柜另有常服、猫耳睡衣、制服、女仆装、冬装、居家服和节日装七套独立服装，共用全套走跑、手势、道具与作息动作。
- Q 版窗口宽度可调至 120–900 像素，Live2D 可调至 240–900 像素。滚轮、右键菜单和设置里的「角色大小」使用同一范围。两种形态分别记住大小，切换时尽量保持脚底位置不变。
- 窗口置顶、背景透明；位置和大小在正常退出时保存。
- 模型、运行库及贴图均在新项目内，不依赖旧项目目录或远程 CDN。

桌面宿主提供 `set_mood()` 与 `set_lip_sync_level()` 接口。聊天请求触发思考表情，回复完成后触发开心表情。开启语音合成后，流萤朗读聊天回复和桌面气泡时会实时驱动 Live2D 口型同步。

### 任务提醒

在桌面端的聊天模式里直接告诉流萤“十分钟后提醒我喝水”“明天下午三点提醒我开会”或“每天早上八点提醒我吃早饭”。流萤调用提醒工具保存任务后，会在聊天里确认时间和内容。

也可以右键桌宠选择「任务提醒」，或打开「设置 → 常规 → 管理提醒」。聊天和手动添加的任务共用一份列表，可选中任务后点击「取消选中提醒」。

到点后，流萤会在桌宠旁弹出气泡，同时显示一份独立的桌面通知，供你查看并确认。开启陪伴语音自动播放后，流萤也会读出提醒。正在气泡里打字或等待回复时，桌面通知会先出现。

关闭提醒窗口或隐藏对话窗口后，提醒仍然有效。完全退出应用期间无法弹窗，错过的提醒会在下次启动时补发。同一条每日提醒只补发一次，确认后按原时间继续。任务保存在本地数据目录的 `reminders.json`。

### 游戏时的桌宠设置

在「设置 → 桌面角色 → 角色外观 → 游戏时角色帧率」调整 Live2D 动画上限。全屏应用和已识别的窗口化游戏默认使用 10 FPS，可调至 10–120 FPS，拖到最右可取消上限。回到普通桌面状态后恢复 30 FPS。这个设置只影响桌宠动画。

Windows 版检测到《无畏契约》《英雄联盟》《三角洲行动》《穿越火线》或《地下城与勇士》的已知进程时，会自动启用游戏兼容模式。游戏和流萤可以按任意顺序启动。置顶、鼠标跟随、气泡、快捷键和陪看都按你的设置运行。

右键桌宠选择「锁窗陪看」，再选中游戏窗口。兼容模式下使用 Windows Graphics Capture，系统可能在窗口边缘显示捕获提示。画面不可用时会等待恢复，不会改抓整个桌面。暂停、结束或切换目标会释放窗口捕获会话。

点击陪看提示条上的「−」即可隐藏，陪看继续运行。「×」会结束陪看。右键桌宠选择「显示提示条」可恢复，也可在「设置 → 桌面角色 → 实时陪看」切换「显示陪看提示条」。重启后会记住这个选择。

其他游戏也可以在「角色外观」开启「持续启用游戏兼容模式」。重启流萤后仍生效。关闭开关后恢复自动检测。

要添加自动识别的游戏，在数据目录 `.fireflycw` 下新建 UTF-8 文件 `game-compatibility.txt`，每行填一个完整的游戏进程名（如 `ExampleGame.exe`），保存并重启桌面端。按名称精确匹配，忽略大小写。

### 语音合成（可选）

打开「设置 → 语音合成 → 本地模型」。先用「添加整合包」选解压后的引擎目录，再用「添加语音包」选音色目录，点击右上角试听。两个列表可以分别切换；每个整合包记住自己使用的语音包。移除记录不会删除磁盘文件。试听不会自动打开播报。

- **使用流萤参考音**：添加 [ZipVoice 模型目录](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/sherpa-onnx-zipvoice-distill-int8-zh-en-emilia.tar.bz2)，将 [vocos_24khz.onnx](https://github.com/k2-fsa/sherpa-onnx/releases/download/vocoder-models/vocos_24khz.onnx) 和 [lexicon-en-us.txt](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/lexicon-en-us.txt) 放在 `encoder*.onnx`、`decoder*.onnx`、`tokens.txt`、`lexicon.txt` 旁。导入流萤语音包，或选一段 16 位 PCM WAV 干声并填写对应台词。支持随情绪切换参考音。
- **使用模型自带音色**：可直接添加 sherpa-onnx 格式的 [Piper / VITS](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-piper-zh_CN-xiao_ya-medium-int8.tar.bz2) 或 [Kokoro](https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/kokoro-int8-multi-lang-v1_0.tar.bz2) 目录。保留 `tokens.txt` 和配套词典，Kokoro 还需 `voices.bin`。有多个主模型时直接选择 `.onnx` 文件。音色编号从 0 开始，示例 Kokoro 多语言包的小贝为 45。
- **Qwen3-TTS Base**：将已装好 `qwen-tts` 和 `soundfile` 的 `runtime/python.exe` 或 `.venv/Scripts/python.exe` 和完整的 Base 模型目录 `model/` 放在同一个整合包根目录中。添加根目录后选择参考音语音包。[内置加载器](src/fireflyccw/voice/qwen3_base.py) 使用模型默认语速。
- **GPT-SoVITS**：从同一个「添加整合包」入口选择带 `runtime` 和 `api.py` 或 `api_v2.py` 的目录。原有整合包与流萤语音包会自动出现在对应列表里。
  - **硬件要求**：推荐 **NVIDIA 独立显卡（6GB 及以上显存，支持 CUDA）**；4GB 显存可开启半精度（FP16）尝试。
  1. 从 [GitHub Releases](https://github.com/whereareme/FireFlyCCW/releases) 下载可选附件 `firefly-v4-voice-pack.zip` 并解压（仅供个人学习与体验，严禁商用）；
  2. 下载官方 **GPT-SoVITS v4 Windows 整合包**（[官方中文语雀文档与国内网盘](https://www.yuque.com/baicaigongchang1145haoyuangong/ib3g1e) / [Hugging Face](https://huggingface.co/lj1995/GPT-SoVITS-windows-package)）并解压到纯英文目录；
  3. 在设置页依次选择 GPT-SoVITS 整合包根目录和语音包文件夹，点击「启动并试听」即可自动后台托管运行（退出桌宠自动关闭释放显存）。
- **云端语音**：选服务商，点「去获取密钥」，登录后新建 API Key，复制回设置页，点「保存并试听」。[硅基流动](https://cloud.siliconflow.cn/account/ak) 可直接选中文预设，或上传参考音频创建音色。[Fish Audio](https://fish.audio/app/api-keys) 可留空使用默认声音，也可粘贴声音详情页链接或音色 ID。要沿用流萤的音色，可开启「使用流萤参考音」，每次合成时会将对应情绪的参考音和台词发送给当前服务商。模型、语速和地址在「更多设置」中。

#### 自定义整合包和语音包

其他 TTS 项目可将模型、推理脚本和环境放在同一目录，附带 `tts-engine.json`。用户只需选择整合包目录，不必单独指定脚本或启动服务。示例：

```json
{
  "name": "我的本地引擎",
  "engine": "my-tts",
  "model": "model",
  "python": "runtime/python.exe",
  "adapter": "adapter.py",
  "voice_mode": "reference"
}
```

路径相对整合包根目录。`python` 留空时自动查找包内运行环境，找不到时使用应用的 Python。`adapter.py` 实现 `load_bundle(path, voice_pack)` 返回实例，以及 `synthesize(model, request, output_path)` 写出 16 位 PCM WAV；不需要在加载时读取音色的脚本也可实现 `load_model(path)`。`request` 包含 `text`、`sid`、`speed`、`mood`、`reference` 和 `voice_pack`，其中 `voice_pack` 包含 `pack_name`、`pack_dir`、可选的 `sid` 和 `files` 绝对路径映射。切换语音包后会重新加载。

- 参考音模式 `reference`：语音包目录可只放 `default.wav` 和对应台词 `default.txt`（UTF-8），也可提供 `voice-pack.json`，如 `{"name":"流萤","default_ref":{"audio":"default.wav","text":"我先做个示范。"}}`。可选 `emotion_refs` 按情绪映射音频与文本。`request["reference"]` 提供 `ref_audio_path`、`prompt_text`、`prompt_lang`、`emotion_key`。旧流萤 v4 包的专属权重仅供 GPT-SoVITS 使用。
- 资源模式 `custom`：可直接选择配套音色目录，或在其 `voice-pack.json` 中指定资源，如 `{"name":"我的音色","engine":"my-tts","files":{"speaker":"speaker.bin"}}`。`files` 里的路径相对语音包目录。标明 `engine` 的语音包只在对应整合包下显示。
- 模型内置说话人也可保存成语音包，例如 `{"name":"小贝","engine":"kokoro","speaker_id":45}`。Kokoro 还支持选择含 `voices.bin` 的语音包目录。

真实渲染验证：

```powershell
uv run --locked python -m fireflyccw.cli desktop --check --screenshot .fireflycw/live2d-check.png
```

检查会短暂打开窗口，验证 WebGL、表情、视线和口型后退出；成功时保存透明 PNG 截图。

## 本地数据

源码 checkout 默认运行数据保存在项目 `.fireflycw/`；安装包按上文的平台目录保存。

- `chat/<session>/`：该聊天会话的 checkpoint 和工具文件；
- `code/<project>/`：该代码项目的 checkpoint、工具文件和编程记忆；可绑定指定 workspace。
- `desktop.ini` 保存 Live2D 桌面窗口的位置、大小和服装选择。
- `conversations.sqlite`：桌面对话列表和显示消息；对应 Agent 执行历史仍保存在各自 checkpoint 中，记忆账本另行保存。
- `attachments/<conversation_id>/`：会话附件原文件；待发与已发送的消息关联记录在 `conversations.sqlite` 中。

聊天会话和编程项目各自保存记录。旧版写作数据留在原目录，不会被删除。

编程模式的仓库工具只访问工作区内路径，`run_command` 在 Windows 上通过 PowerShell 执行，并在默认 `request_review` 权限策略下先请求人工审批；`turbo` 只表示用户主动选择的会话权限模式。工作区路径检查和审批提示不是 Windows 操作系统级沙箱：没有容器、受限 token 或 Job Object 隔离。用户必须在 shell 执行前批准命令，并自行承担已批准命令对系统和工作区的影响。

## 开源协议与第三方资源声明

本项目自研代码采用 [MIT License](LICENSE) 开源。

随包的第三方运行库、Live2D 模型及角色相关资源**不适用**本项目的 MIT 协议，仍受各自原有协议与权利归属约束。`src/fireflyccw/live2d/ATTRIBUTION.md` 和 `src/fireflyccw/live2d/UPSTREAM-LICENSE` 是分发时必须保留的说明文件：

- `src/fireflyccw/live2d/assets/live2d/firefly/`（来自 `Scighost/Firefly`，上游署名 `bilibili@是依七哒`）：按上游说明仅限个人学习和技术研究用途，**禁止商业用途**。
- `src/fireflyccw/live2d/assets/live2d/Core/live2dcubismcore.min.js`：适用 Live2D Proprietary Software License（专有软件许可），需遵守 Live2D 官方许可条款。
- 角色设定与头像等流萤（Firefly）相关素材涉及二次创作内容，相关 IP 权利归原版权方所有，仅供学习与交流使用；如有侵权请联系移除。
- PixiJS 与 `pixi-live2d-display` 保留各自的 MIT 声明。
- PaperRefine 学术规则资料按 `src/fireflyccw/writing/academic/LICENSE.paper-refine` 中的 MIT 协议使用。

如果需要商业分发或替换角色资源，请先移除受限模型与角色素材并替换为拥有相应分发权限的资源；不要把当前仓库中的模型文件单独重新打包成通用素材包。

## 官方资料

- Deep Agents：<https://docs.langchain.com/oss/python/deepagents/overview>
- SDK 快速开始：<https://docs.langchain.com/oss/python/deepagents/quickstart>
- 持久化执行：<https://docs.langchain.com/oss/python/langgraph/durable-execution>
- Deep Agents 源码：<https://github.com/langchain-ai/deepagents>

部署记录见 `docs/DEPLOYMENT.md`。
Live2D 来源与运行库说明见 `src/fireflyccw/live2d/ATTRIBUTION.md`。
