# PC 控制端（非官方米家兼容工具）

> 本项目为**社区独立开发的非官方桌面兼容工具**，与小米公司不存在隶属、授权、合作或背书关系，
> 不替代官方服务。“米家”“Mi Home”“小米”仅用于客观描述兼容对象，相关商标权归其权利人所有；
> 项目名称、原创图标和界面不使用米家标识。
>
> 仅面向个人用户在自有设备上的控制与兼容使用。凭据仅保存在本机，项目不收集凭据，
> 不向作者或无关第三方上传，不提供账号代取 token、批量导入、预置 token 库或抓包辅助，
> 也不规避登录风控、频率限制、设备指纹或其他额外技术防护。必须依赖云端的功能会在文档中如实说明。
>
> 代码依据公开协议资料、功能需求、独立逆向分析与自有账户验证另行编写，不是对反编译代码的翻译式改写；
> 不含小米官方客户端二进制、完整插件包或反编译源码。设计文档与提交历史用于保留独立开发证据。

> 当前为 **0.8.0 候选版本（RC / Beta）**，不是 1.0 稳定版；设备分页已按协议字段实现
> （`has_more` → `next_start_did`），超过 200 台的真实账号与部分真机兼容性仍需验证。

Windows（Windows 7 SP1 起）与 Linux 上的米家设备控制端：**纯标准库 Python + 手写网页 UI**，
不需要装任何第三方 Python 包，也不依赖 Electron。项目聚焦官方客户端未覆盖的 PC 使用场景。

> 当前版本 **0.8.0-rc.3**（待发布候选）。变更明细见 [CHANGELOG.md](CHANGELOG.md)，
> 插件化内核见 [docs/06-插件化内核.md](docs/06-插件化内核.md)，功能对照见
> [docs/04-功能对照.md](docs/04-功能对照.md)，逆向笔记在 [docs/reverse/](docs/reverse/)。

---

## 能做什么

| 能力 | 状态 | 说明 |
|---|---|---|
| 设备列表 / 卡片网格 | ✅ | 房间分组、在线状态、开关一眼可见 |
| 常用设备 | ✅ | 星标加入常用；独立页面聚合**所有家庭**的收藏与快捷操作卡片，标注所属家庭、支持按家庭筛选/搜索；打开客户端默认进入，全部设备列表与家庭隔离不变 |
| 设备控制 | ✅ | 由 MIoT spec 自动生成控件（开关/滑杆/枚举/动作），不可用态按规则置灰；滑杆旁有**精确数值输入与 ± 微调**，也可用键盘输入 |
| 设备详情 | ✅ | 双栏：左控制、右状态与故障码；插件文案自动同步 |
| 设备信息 / 改名 | ✅ | 型号、厂商、固件、序列号、IP、MAC、token（打码）、最后上报；可改名 |
| 房间 | ✅ | 新建 / 重命名 / 删除 / 设备搬家；家庭改名 |
| 场景 | ✅ | 卡片一键执行；**新建（可多动作）与编辑** |
| 定时 / 预约 | ✅ | 列表与启停；**新建、改时间、删除**；每天 / 法定工作日 / 节假日 / 每周选周几 |
| 消息 | ✅ | 按类型的最新消息、未读数、全部标为已读、单条删除、**每台设备的历史消息** |
| 自动化 | ⚠️ | 列表、启停、改名改动作可用；**新建任意触发不可行**（见下文「已知限制」） |
| 添加设备 | — | **当前不做**（本版本不提供扫码配网/蓝牙配对/绑定；未来可能考虑在本机添加非米家设备，届时另定范围） |
| 账号 | ✅ | 扫码登录后**无需重启**即切到账号数据；「账号与同步」里可**退出登录**（只删本机凭据，不影响手机米家）；Windows 凭据用当前用户 DPAPI 加密（旧明文自动迁移） |
| 多家庭 | ✅ | 侧栏「家庭」页：列出家庭并切换，支持新建/重命名/删除自己创建的家庭；设备按当前家庭隔离；消息按家庭分组 |
| 版本与自动更新 | ✅ | 侧边栏品牌旁常驻版本号；点击进入「扩展与更新」：发现新版本先看更新内容，再确认更新并重启；下载后 SHA-256 校验，失败自动回滚并提示 |
| 扩展与更新 | ✅ | 侧边栏独立页面：上半区管理客户端更新（检查/说明/确认更新并重启），下半区为插件管理（展示 9 个内置能力插件与可选桌面/工具插件，支持安装/启用/停用/卸载并热生效） |
| 托盘图标 | ✅ / 可选 | Windows 使用原生右下角图标；Linux 提供可选托盘插件（AppIndicator / StatusNotifierItem，需系统 PyGObject 与 Ayatana AppIndicator，缺失时自动回退无界面模式） |
| AI Agent CLI | ✅ 可选插件（默认不安装/不启用） | 先在「扩展与更新」点“安装”再“启用”（热生效），随后可用 `mihome-pc agent …` / Windows `mihome-agent.cmd …`：JSON 输出、稳定错误码、`--compact`/`--fields` 精简、设备列表过滤分页（`--limit/--offset/--query/--online-only`）、**MCP stdio 服务**（`agent mcp`，默认只读、`--allow-write` 开放写入）、`api` 端点白名单与响应脱敏、`X-Mihome-Client: agent-cli` 审计标识；不读凭据/token，只走本机回环 API；`select-home` 在共享实例需显式 `--session-home`；**不支持 Windows 7**（支持 Windows 10/11 与 Linux）；可用 `MIHOME_PC_AGENT_CLI=0` 禁用 |
| 蓝牙 BLE | ✅ 可选插件（默认不安装/不启用） | 先在「扩展与更新」安装并启用，再使用 `mihome-pc bluetooth` / Windows `mihome-bluetooth.cmd`：适配器状态、被动 BLE 广播扫描、已知 BLE 设备、只读 GATT 服务/特征枚举（`status` / `scan` / `known` / `inspect`）；Windows 10/11 用 PowerShell 5.1 + WinRT，Linux 用 BlueZ 的 `bluetoothctl` + `busctl`；**当前不配对、不写入、不提供添加设备**，不支持 Windows 7 |

## 界面

下面全部是**演示模式**（未登录）的截图，设备与家庭名都是虚构的：

| 全部设备（spec 自动生成控件） | 设备详情（双栏） |
|---|---|
| ![设备列表](docs/images/home.png) | ![设备详情](docs/images/device.png) |

| 场景（执行 / 编辑 / 拖拽排序） | 消息中心 |
|---|---|
| ![场景](docs/images/scenes.png) | ![消息](docs/images/messages.png) |

![常用设备：跨家庭聚合、家庭标签与筛选](docs/images/common.png)

![扩展与更新：客户端更新 + 可选插件安装/启用（默认未安装）](docs/images/extensions.png)

深色主题预览：[首页](docs/images/home-dark.png) · [设备详情](docs/images/device-dark.png)。

## 下载与安装

**最新版从这里下载** —— [Releases · v0.8.0-rc.2](https://github.com/shallow-seek-nothing/mihome-pc-unofficial/releases/tag/v0.8.0-rc.2)

> 本源码树当前版本为 **0.8.0-rc.3**（待发布）；下方下载链接与文件表仍是已发布的
> **0.8.0-rc.2** 产物。rc.3 发布后，链接和文件名同步替换即可。

四件产物与 SHA-256 同步归档在发布页；本机验收副本保留在
`E:\MiHome-PC\20-产物\版本\0.8.0-rc.2\`。上一公开候选仍可从
[Releases · v0.8.0-rc.1](https://github.com/shallow-seek-nothing/mihome-pc-unofficial/releases/tag/v0.8.0-rc.1) 获取。

| 平台 | 文件 | 怎么用 |
|---|---|---|
| **Windows 64 位** | `pc-controller-0.8.0-rc.2-portable-win64.zip` | 解压后双击 `mihome.vbs`；目录里有 `使用须知.txt`，不需要装 Python |
| **Windows 32 位** | `pc-controller-0.8.0-rc.2-portable-win32.zip` | 同样解压即用；Win7 前置条件见下方实测说明 |
| Windows（安装版） | 解压 zip 后运行 `install.ps1` | 装到 `%LOCALAPPDATA%\Programs\MiHomePC`，桌面自动放快捷方式；`-Quiet` 静默 |
| **Debian / Ubuntu（deb）** | `pc-controller_0.8.0-rc.2_all.deb` | `sudo apt install ./pc-controller_0.8.0-rc.2_all.deb`，菜单里出现「PC 控制端 / PC Controller」 |
| **其他 Linux（tarball）** | `pc-controller-0.8.0-rc.2-linux.tar.gz` | `tar xzf …` 后 `sh install.sh`（或 `--prefix ~/.local`），带 `.desktop` 与多尺寸图标 |

> **32 位支持**：当前版本继续支持 32 位 Windows，并提供独立 win32 便携包；后续更新会尽量延续
> 32 位构建与基础兼容性验证。若运行环境或关键依赖变化影响支持范围，将在发布说明中明确注明。
>
> 绿色版内置 Python 3.8，在满足系统前置条件时**解压即用**；当前是 **0.8.0-rc.2 候选版本**，标记为预发布。
>
> **Win7 SP1 实测（0.7.36）**：x64／x86 均已在虚拟机中跑通 Demo。裸 Win7 SP1 需先安装
> UCRT（KB2999226），并按系统安装要求重启；IE8 不支持，已验证 Firefox 115 ESR。
> 本轮覆盖 Demo 服务、接口与界面，不等同于真实账号和真实设备全功能验证。
> 0.7.37 的登录改动与 0.7.38 的品牌、授权及打包改动均未在 Win7 单独复测。
> 详见 [Win7 SP1 x64／x86 实测报告](docs/win7-sp1-compatibility.md)。

### 从旧版升级

**已装 0.8.0-rc.3 及以后：优先用客户端内更新。** 点击侧边栏版本号，或进入侧边栏
「扩展与更新」页面（「账号与同步」里也有入口），检查更新后先看本次更新内容，再决定是否确认；确认后自动下载、校验、替换并重启，
重启完成后页面会提示“更新完毕”。Windows 绿色版/安装版与 Linux 用户目录安装（如 `--prefix ~/.local`）
可用；Linux 系统目录的 `.deb` 安装仍需系统包管理器升级。源码运行时该入口会显示不支持的说明。

**通过「安装到桌面」安装的用户**：退出旧程序，下载并解压新版，双击新包里的
`安装到桌面.cmd` 即可覆盖升级，不需要先卸载。安装器只会结束米家自己的进程，先暂存完整新版，
再替换旧程序；失败时恢复旧版。标准用户数据 `%USERPROFILE%\.mihome-pc` 不会移动或删除，
登录凭据、插件缓存和本地型号目录都会保留，通常不需要重新扫码。

**绿色版用户**：退出旧程序，把新版解压到一个新目录，再将旧程序目录中的整个 `data`
文件夹复制到新版目录，启动新版并确认数据正常后再删除旧目录。不要直接删除唯一的数据副本；
升级前可将 `data` 额外备份一份。

### 从源码跑

```powershell
git clone https://github.com/shallow-seek-nothing/mihome-pc-unofficial.git
cd mihome-pc-unofficial
python -m mihome_pc serve        # 未登录时是演示数据
```

核心与网页界面只需要 Python 3.8+，**没有任何第三方 Python 依赖**；Linux 可选托盘插件会用到
系统自带的 PyGObject / AppIndicator 包（见下），不装也不影响核心功能。

**可选插件规则**：可选插件**可以有第三方依赖**（系统包、Python 包或外部工具），也**可以明确
不支持 Windows 7**；但必须在插件元数据与文档中声明依赖和平台范围，并在依赖缺失、平台不兼容
或插件异常时自动禁用/回退，不能阻止核心 CLI、网页、登录与设备控制。核心与 9 个内置 HTTP
能力插件继续零第三方 Python 依赖并保留 Windows 7 SP1+ 支持。当前 AI Agent CLI 插件明确不支持
Windows 7（支持 Windows 10/11 与 Linux），Linux 托盘插件仅支持 Linux 桌面。

**可选插件默认不安装、不启用**：新装或升级到本版本后，所有可选插件（Agent CLI、蓝牙 BLE、Linux
托盘）都是“未安装”状态，需要在「扩展与更新」页面先点“安装”、再点“启用”。启用即热生效：
CLI/MCP 工具插件在下一次调用时可用，无需重启应用；Linux 托盘子进程会立即启动/停止。
安装状态保存在数据目录 `optional-plugins.json`，不会随版本升级自动启用。

另一个可选工具插件是 **蓝牙 BLE 工具**（`id=bluetooth`）：Windows 10/11 通过 PowerShell 5.1 +
WinRT、Linux 通过 BlueZ `bluetoothctl` + `busctl` 做只读发现/GATT 检查；不配对、不写入、不添加设备。详见
[docs/10-蓝牙BLE可选插件.md](docs/10-蓝牙BLE可选插件.md)。

**当前边界：添加设备暂不做。** 本版本不提供米家扫码配网、蓝牙配对/绑定或设备入网；未来可能
在本机扩展“添加非米家设备”，届时再单独明确范围与文档，当前不承诺也不预先实现。

运行时的行为**按平台分成两套**：

- **Windows**：右下角出现 PC 控制端图标，左键打开界面，**右键可打开数据目录 / 退出**。
- **Linux：可选托盘插件（AppIndicator / StatusNotifierItem）**。`mihome-pc app` 在图形会话里
  检测到 `python3-gi` + Ayatana AppIndicator（或旧 AppIndicator3）时显示托盘图标，菜单为
  「打开 PC 控制端 / 打开数据目录 / 退出」；GNOME 需要 AppIndicator 扩展，KDE / XFCE / Cinnamon / MATE
  等通常自带托盘宿主。库缺失或没有图形会话时自动回退为无界面运行，不影响网页/控制功能；
  可用环境变量 `MIHOME_PC_TRAY=0` 主动关闭。Debian / Ubuntu 可安装：
  `sudo apt install python3-gi gir1.2-gtk-3.0 gir1.2-ayatanaappindicator3-0.1`。
`serve` 模式不启用内置托盘；但在 Linux 桌面且可选托盘插件已安装并启用时，`app` 与 `serve`
都会通过同一个运行时钩子启动托盘子进程（未安装/未启用则无托盘）。
没有托盘时 `mihome-pc app` / `serve` 前台运行停在终端里，`Ctrl+C` 退出；
  后台启动或者终端已经关了，用 **`mihome-pc stop`** 停（它按数据目录里的 `app.lock` 找进程，
  顺手清理过期锁）。关掉浏览器窗口不会结束服务——服务和窗口是解耦的，要退就用 `stop`。

## 登录与退出登录

* 点右上角「扫码登录」，用米家 App 扫码。**确认后界面会自动切到账号数据，不用重启、
  也不用手动刷新**；过渡页会显示账号与设备加载进度，失败时给出原因并可重试。
  凭据写在数据目录的 `credentials.json`，下次启动自动登录。Windows 下该文件用当前用户
  **DPAPI 加密**（旧版明文文件首次读取时自动迁移），换电脑或换 Windows 用户需要重新扫码；
  Linux 下依靠数据目录 `0700` / 文件 `0600` 权限保护，**没有系统级加密、保护强度低于 Windows DPAPI**。
  DPAPI 只保护落盘文件，不隔离同用户下的运行进程；插件拿不到米家 token（只通过核心的
  `ProviderView` 服务接口操作），插件自有密钥统一走 `PluginSecretStore`（同一套 DPAPI/权限存储）。
  完整边界与平台差异见 [docs/08-凭据与插件安全边界.md](docs/08-凭据与插件安全边界.md)。
* 换账号 / 退出：侧栏「账号与同步」→「退出登录」（点两下确认）。它只删**本机**凭据，
  不吊销 `passToken`，手机上的米家 App 不受影响；退出后立刻回到演示模式。
* 0.7.36 及以前的**新装用户**扫码后仍停在演示模式（issue #1：进程只在启动时读一次凭据），
  那条「手动刷新一次」的土办法其实只有重启才起作用。0.7.37 已修，升级即可。
* 0.8.0-rc.2 是插件化新地基的候选版：拆出 8 个内置能力插件与无业务依赖的内核，保留原全部功能，
  接入 11.10.703 的实测协议修正，并做了界面重做；旧 637 条测试不改，另增内核/路由/协议测试。详见
  [CHANGELOG.md](CHANGELOG.md) 与 [docs/06-插件化内核.md](docs/06-插件化内核.md)。
  验收反馈的“进设备慢、空调状态空、控制不跟手”已定位修复：日常状态读取恢复 ds1 快缓存（ds2 仅保留
  为显式探测），设备信息卡不再做 3 秒 TCP 探测，前端轮询限制单请求在途；刷新改为事件驱动为主、
  仅页面可见时 10 秒低频兜底（隐藏暂停）；见
  [验收报告 §3.4](docs/07-0.8.0-rc.2-验收报告.md)。
  常用设备已升级为**跨家庭聚合**：所有家庭的本地 ★ 收藏都在这一页，卡片标注所属家庭，可按家庭筛选，
  页内说明逻辑；「全部设备」仍按当前家庭隔离。设备列表已支持分页（`has_more` →
  `next_start_did` 写入下一页 `start_did`），不再固定 200 台单页；超 200 台真机账号待验证。
  搜索功能已有并覆盖家庭名。
* 0.8.0-rc.1 是 0.8.0 的首个候选版本，汇总多家庭、常用设备快捷卡片与参数精确微调，供发布前验证。
* 0.8.0-rc.3 加固账号凭据落盘（Windows DPAPI、旧明文自动迁移、续期保留轮换 `pass_token`），
  并新增客户端内自动更新与显著位置版本号展示；更新前先展示更新内容并由用户确认。
  新增侧边栏「扩展与更新」页面（Windows / Linux 通用），整合更新管理、内置插件总览与可选插件
  安装/启用/停用/卸载（默认未安装，热生效）。
  另新增 Linux 可选托盘插件（可选系统依赖：PyGObject + Ayatana AppIndicator），缺失时自动回退无界面模式。
* 0.7.48 滑条支持精确微调：详情页和常用设备的滑条旁增加数值输入框与 ± 按钮，时间滑条改成时间输入。
* 0.7.47 新增「常用设备」页并作为默认首页：星标即加入常用，页面集中显示常用设备的快捷操作卡片。
* 0.7.46 新增多家庭：独立「家庭」页支持切换/新建/重命名/删除，设备按当前家庭隔离；消息按家庭分组。
* 0.7.45 优化首页加载与页面切换：设备卡片先出、状态批量回填，加骨架屏和页面/弹窗过渡动画。
* 0.7.44 修复电视遥控面板：静音后图标消失，音量/方向等遥控键点了没有反应。
* 0.7.43 修复 `serviceToken` 过期后设备列表变空、界面仍显示「已登录」的问题：现在会自动用
  `passToken` 续期并重试，不再需要手动刷新或重启。
* 0.7.42 修复会话 Cookie 未合并、302 中间响应的 `serviceToken` 未读取，以及旧 `location`
  换取失败后的回退；真实扫码、凭据刷新和设备列表加载均已验证。
* 凭据文件损坏时界面会显示「凭据文件无法读取，请重新扫码登录」，不再是白屏或整页报错。

## 命令行

> 可选插件（`agent`、`bluetooth`、Linux `tray`）默认**未安装、未启用**；请先打开界面
> 「扩展与更新」→「插件管理」安装并启用。启用后无需重启，下一次 CLI/MCP 调用即生效。

```powershell
python -m mihome_pc app          # 桌面模式：浏览器 app 窗口 + Windows 托盘
python -m mihome_pc serve        # 只起本地网页（未登录时是演示数据）
python -m mihome_pc stop         # 停掉在跑的实例（Linux 唯一退出方式；读 app.lock）
python -m mihome_pc login        # 扫码登录，凭据存 ~/.mihome-pc/credentials.json
python -m mihome_pc devices      # 列出设备
python -m mihome_pc view DID     # 打印该设备 spec 生成的控件
python -m mihome_pc probe DID    # 可用性矩阵探测（默认演练，--commit 才写入）
python -m mihome_pc selftest     # 离线自检（不需要账号）
python -m mihome_pc selftest --env   # 附带数据目录/凭据/spec/插件文案的状态
python -m mihome_pc agent status --compact   # 可选插件：AI Agent 用 JSON CLI（见 docs/09）
python -m mihome_pc agent schema --compact   # 机器可读命令清单
python -m mihome_pc agent mcp                # 可选：MCP stdio 服务（默认只读；--allow-write 开放写入）
python -m mihome_pc bluetooth status --compact        # 可选：蓝牙 BLE 适配器状态（Windows 10/11 或 Linux）
python -m mihome_pc bluetooth scan --seconds 8 --compact   # 被动扫描 BLE 广播
python -m mihome_pc bluetooth known --compact               # 已知 BLE 设备（WinRT / BlueZ）
python -m mihome_pc bluetooth inspect AA:BB:CC:DD:EE:FF --compact  # 只读 GATT 枚举
```

装成 deb/tarball 之后，命令就是 `mihome-pc app` / `mihome-pc serve` / `mihome-pc stop`
（launcher 会把请求转给系统的 `python3`；`MIHOME_PC_PYTHON` 可指定解释器）。
AI Agent 使用的可选 CLI 插件说明见 [docs/09-AI-Agent-CLI.md](docs/09-AI-Agent-CLI.md)
（Windows 绿色版/安装版目录里对应 `mihome-agent.cmd`）。
**玩法由用户/自己的 AI Agent 自行探索**：CLI/MCP 提供基础控制原语，不内置所有固定场景。
例如可先读设备能力，再用 `2.2` 亮度 / `2.3` 色温 / `2.1` 开关组合出呼吸灯或“任务完成/遇到问题”
状态灯，并在结束后恢复原状态；`agent schema` 的 `composition` 字段与 MCP
`initialize.instructions`、扩展页插件说明都会提示这一点。
蓝牙 BLE 可选插件见 [docs/10-蓝牙BLE可选插件.md](docs/10-蓝牙BLE可选插件.md)
（Windows 目录里对应 `mihome-bluetooth.cmd`；Linux 需要 BlueZ `bluetoothctl` + `busctl`）。

## 日志与排障

日志统一写在数据目录的 `logs/mihome-pc.log`（默认 2 MiB 滚动、留 5 份），一行一条：

```
2026-11-26T19:26:15.007+08:00 WARNING web      ec383171 api GET /api/device -> 400: did required
```

时间（ISO8601，带毫秒与时区）/ 级别 / 模块 / 请求 id / 正文。失败弹框里显示的
「请求 ID」与这一行的 `ec383171` 是同一个值，用户贴出来就能直接定位这一次请求。

* `mihome-pc --log-level debug serve`（或 `MIHOME_PC_LOG_LEVEL=debug`）打开详细日志，默认 `info`
* 失败不再是一闪而过的 toast，而是一个**诊断框**：哪个操作失败、人话说明、
  请求 ID / HTTP 状态 / 错误码 / 接口路径，以及一键「复制诊断信息」
* `mihome-pc report` 把日志与系统信息打成一个 zip（**不含凭据、不含设备 token**），
  报 bug 时只发这一个文件
* 未捕获异常写到 `logs/crash-<时间>.log`（pythonw 下没有控制台，这是唯一现场）；
  `mihome-pc selftest --env` 会列出日志路径、当前级别、崩溃记录数
* 密钥（`serviceToken` / `passToken` / 设备 token / Cookie / Bearer）在写盘前统一打码成
  `a1b2…(32)`；**错误码与 did 不脱敏**，否则没法排障
* 崩溃回溯、stderr、Windows 启动异常走同一脱敏规则；`report` 打包旧日志时再过滤一次，
  真实 token 别名、单引号字典、转义 JSON、短密码与登录 ticket 也有对抗回归覆盖

细节见 [docs/05-日志与排障.md](docs/05-日志与排障.md)。

网页支持深链接：`/?did=<did>` 设备页、`/?view=common`、`/?view=all`、`/?view=scenes`、`/?view=messages`、
`/?view=account`、`/?room=客厅`、`/?theme=dark`。

键盘：`/` 聚焦搜索、`Esc` 关闭弹窗/返回列表、搜索框里 `Enter` 直接打开唯一匹配的设备。

想看看「空账号」长什么样：`MIHOME_PC_DEMO_EMPTY=1 python -m mihome_pc serve`。

## 常用设备与快捷操作卡片

启动后默认进入「常用设备」页。在「全部设备」里点卡片右上角 ☆ 把设备加入（或移出）常用；
常用页会按设备显示快捷操作卡片：空调的开关/模式/温度、灯光的亮度/色温、
音箱的音量/静音等。官方没有提供快捷定义的设备会退回普通设备卡片。

快捷卡片配置来自官方的 `card_control_miotspec_config`，客户端按需获取并缓存在本机数据目录，
**不随安装包发布**；未联网或取不到配置时照常显示普通设备卡片。没有常用设备时，页面会提示去全部设备添加。

## 型号名、设备图标与卡片布局（可选，本地生成）

**默认界面是通用的**：设备名用设备自己的 `model` 字段（例如 `minij.washer.v5`），
没有设备产品图，卡片使用通用布局。仓库与安装包**不包含**中文型号目录、设备图标和逐型号卡片布局——这些额外数据来自米家安装包，
本项目没有再分发权（见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 风险 1）。

如果你拥有米家安装包，可以**在你自己的机器上**生成，仅本机使用、不要公开再分发：

```powershell
python tools\make_catalog.py          # -> <数据目录>\catalog\catalog.json
python tools\make_card_layouts.py     # -> <数据目录>\catalog\card_layouts.json
```

生成前需要先准备解包后的 APK 资源，路径相对源码仓库根目录：

* `reverse\apk\unpack\assets\device_config\plugin_config_cn-zh_cn`（型号目录，含设备图标 `ic`）
* `reverse\apk\unpack\assets\cardControl\configDes.json`（逐型号卡片布局）

米家 APK 本质是 zip，解开后把上面两个文件放到对应位置即可；如果解包目录在仓库外，
可以复制进仓库，或用目录联接让它出现在仓库的 `reverse\` 下。

`make_catalog.py` 会写出 `catalog.json` 和 `catalog_categories.json`，其中 `catalog.json` 就是设备图标的来源；
`make_card_layouts.py` 写出 `card_layouts.json`。**生成或补回文件后需要重启应用**（服务端启动时加载型号目录，
只刷新浏览器不会重新读取）。

* 数据目录默认 `%USERPROFILE%\.mihome-pc`（绿色版为程序目录旁的 `data\`）；
* 程序**优先加载**该目录里的文件，没有就自动用通用界面（无中文名、无设备图标）；
* **升级安装不会删除**这些文件（安装脚本只覆盖程序目录，数据目录保持不动）；
* 生成的 JSON 请不要提交到公开仓库或再次分发。

## 许可证与使用边界

自 **0.7.38** 起，本项目自有内容采用 **PolyForm Noncommercial 1.0.0**，版权人
**shallow-seek-nothing**。允许个人及其他非商业目的使用、修改和分发；商业使用需要另行取得权利人的授权。
完整条款见 [LICENSE](LICENSE)。本项目从此属于**源码可见的非商业许可软件**，不再称为 OSI 意义上的开源软件。

**0.7.37 及更早版本仍适用 MIT**，旧许可证保留在 [LICENSES/MIT.txt](LICENSES/MIT.txt)；
本次切换不追溯撤销旧版本已经授予的权利。两个历史 Git 署名 `MolaChat` 与
`shallow-seek-nothing` 已经版权人确认为同一人。

项目许可证只覆盖作者拥有权利的原创代码、测试、原创文档与原创图标。第三方资源的来源与边界见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)；NOTICE 用于说明权利边界，**不是授权，也不能替代授权**。
内嵌 CPython 等第三方组件继续适用其原许可证。

本项目不嵌广告、不做付费增值、不提供收费商业支持，也不接受与功能挂钩的捐赠。

> 本项目按“现状”提供，不提供任何明示或默示担保；使用者应自行评估设备控制、账号和系统兼容性风险。
> 免责声明不构成对任何依法应承担责任的豁免。运行时下载的插件文案仅缓存在本地 `data/` 目录，
> 不随仓库或安装包分发。

## 已知限制（与 `docs/04-功能对照.md` 一致，都写清楚了，不假装支持）

1. **设备列表分页已实现**（`has_more` / `next_start_did`，单页 `limit=200`，按 did 去重并带游标防死循环）；
   超过 200 台的真实账号尚未实测（现有真机账号 15 台、`has_more=false`）。
2. **场景 / 定时的新建依赖账号里已有一条同类场景作模板**（服务端校验 `sc_id` 与动作信封，手拼会被 `-998` 拒）；
   空账号是明确降级提示，**不是无条件新建**。执行与编辑不受影响。
3. **参数动作**：设备详情页能按 spec 生成 inline 输入并下发；**场景 / 定时编辑器不支持带参数动作**
   ——前端不列出、后端在写云端之前拒绝（fail-closed）。
4. **inline 动作的真机边界**：随包夹具没有 inline 动作，合成夹具通过**不等于**所有真实型号已验证。
5. **「下次执行时间」**：每天/每周精确；工作日按周一至周五估算，**未计法定节假日与调休**；
   法定节假日**不显示本地确定日期**（由云端判定）。
6. **自动化任意触发**、**新消息实时推送**、**添加设备**仍然不做，理由见 `docs/阶段总结.md`。
   当前不做米家扫码配网、蓝牙配对/绑定与设备入网；未来可能考虑本机添加非米家设备（届时另定）。

### 其它限制

* **新建自动化（设备事件触发）**：服务端会校验触发里的 `sc_id` 是否对应当前设备的
  spec-scene 表；手拼触发和原样复制已有触发都被 `-998 CheckTriggerConditionSrcKey…` 拒绝。
  这张表不在 miot-spec JSON 里，需要另做逆向。定时类自动化不受影响（`sc_id: 12` 是固定的）。
* **添加设备**：**当前不做**（米家扫码配网、蓝牙配对/绑定、设备入网）；未来可能考虑本机添加非米家设备。
* **消息推送**：没有常驻长连接；侧栏未读数每 45 秒轮询一次（页面不可见时跳过），不是实时推送。
* **Win7**：0.7.36 已在 Win7 SP1 x64／x86 虚拟机完成 **Demo 实测**；当前包需系统安装 UCRT
  并按安装要求重启，IE8 不支持，Firefox 115 ESR 已验证。真实账号与设备、Chrome 109、
  无 KB2533623 对照及随包内置 UCRT 尚未验证，详见 [实测报告](docs/win7-sp1-compatibility.md)。

## 架构

```
mihome_pc/
  kernel/        PluginRegistry + Request + 响应/错误契约（无业务依赖）
  plugins/       8 个内置能力插件：core/account/devices/favorites/homes/scenes/timers/messages
  crypto/        RC4 + AES(CBC/GCM)                    协议层
  xiaomi/        sign / cloud / auth / spec / arsc    协议层（纯函数，可离线测）
  domain/        model（spec→控件）/ availability / scene / timer /
                 automation / message / plugin_text     纯逻辑，无 IO
 web/           server（仅 HTTP 门禁/静态/JSON/日志 + Provider re-export）+ static（手写 JS，无框架）
 providers/     Provider 适配层（base/demo/support + Cloud 能力 Mixin + 兼容门面）
  tray*.py       Windows 托盘（PowerShell 优先，ctypes 兜底）
packaging/       三个平台产物 + 结构校验
```

所有 51 条业务 API 由插件注册，内核只解析依赖顺序和路由；`GET /api/plugins` 或
`python -m mihome_pc plugins` 可查看插件图。界面仍完全由 spec 驱动：新增一台设备不需要写任何 UI 代码。

## 开发

```powershell
python -m unittest discover -s tests   # 665 用例，全部离线
python -m ruff check .                 # 目标 py38；注意别显式给路径，会绕过 exclude
python packaging\build_win.py --clean  # 出 Windows x64 产物
python packaging\build_win32.py --clean  # 出 Windows x86 产物
python packaging\build_deb.py          # 出 Linux 产物
python packaging\verify_deb.py         # 产物结构校验
python packaging\check_release.py      # 发版前一致性检查（版本/产物/哈希）
```

每个功能都走了同一条验证线：单元测试 → `ruff` → `selftest` → **真账号实测**（包括改完再复原），
然后才打包。真机验证时对真实设备做的改动都会还原（改房间名、搬设备、建场景、改定时等都会复原或删除）。

## 目录

* [CHANGELOG.md](CHANGELOG.md) —— 每个版本做了什么、踩了什么坑
* [docs/发布检查清单.md](docs/发布检查清单.md) —— 发版前照这张表走（`python packaging/check_release.py`）
* [docs/阶段总结.md](docs/阶段总结.md) —— **逐条对照目标要求**：做到了什么、证据在哪、还剩什么
* [docs/03-现状与待办.md](docs/03-现状与待办.md) —— 当前状态与下一步
* [docs/04-功能对照.md](docs/04-功能对照.md) —— 对照米家 App 的功能矩阵
* [docs/06-插件化内核.md](docs/06-插件化内核.md) —— 0.8.0-rc.2 的插件契约、内置插件与重构边界
* [docs/07-0.8.0-rc.2-验收报告.md](docs/07-0.8.0-rc.2-验收报告.md) —— 本轮验收证据、兼容性结果与发布记录
* [docs/win7-sp1-compatibility.md](docs/win7-sp1-compatibility.md) —— Win7 SP1 x64／x86 实测结论、前置条件与未验证边界
* [docs/reverse/](docs/reverse/) —— 协议、spec、插件、局域网四层逆向笔记
* [packaging/README.md](packaging/README.md) —— 三个平台的打包细节与坑
