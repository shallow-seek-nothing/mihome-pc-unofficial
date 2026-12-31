# AI Agent CLI（可选插件）

给 AI Agent（或脚本）用的 JSON 命令行：**不直接读凭据、不接触米家 token**，所有操作都走本机
HTTP API（与网页界面共用同一批插件路由）。它本身是一个**可选工具插件**（`id=agent_cli`）：
不占任何 HTTP 路由、不在 `builtin_plugins()` 的 HTTP manifest 里，也不在 9 个内置能力插件 /
56 条接口的统计中。

> **默认不安装、不启用**：新装或升级到本版本后，`agent_cli` 处于“未安装”状态；
> 请先在「扩展与更新」→「插件管理」点“安装”，再点“启用”。启用是热生效的——下一次
> `mihome-pc agent ...` / `agent mcp` 调用立即读取新状态，不需要重启应用。
> 插件管理接口 `POST /api/plugins/manage` 不在 Agent CLI 的 `api` 白名单里，Agent 不能自行启停插件。

## 0. 平台与依赖规则

- **明确不支持 Windows 7**：本插件支持 **Windows 10/11** 与 **Linux**，不承诺也不验证
  Windows 7 上的行为。核心客户端与内置 HTTP 能力插件对 Windows 7 SP1+ 的支持不变；
  这是可选插件自己的平台范围。
- **可选插件允许有依赖**：按项目新规则，`agent_cli` 后续可以使用第三方依赖（系统包、Python 包
  或外部工具），不再受“只能标准库”的约束。
- 当前版本仍保持零第三方依赖（`dependencies: []`），可直接使用 Windows 包内嵌解释器或
  系统 Python 3.8+ 运行；若未来引入依赖，会在插件元数据、`agent schema`、`/api/plugins`、
  扩展与更新页面和本文档中声明，且依赖缺失时不得影响核心功能。
- 上述平台与依赖信息可在 `agent schema` 的 `platforms` / `unsupported_platforms` /
  `dependencies` / `platform_note` 字段，以及 `/api/plugins` 的 `optional_tool_plugins` 中读取。

## 1. 调用方式

以下命令仅在 **Agent CLI 插件已安装并启用** 后可用（默认不可用；安装步骤见上）。

| 环境 | 命令 |
|---|---|
| 源码运行 | `python -m mihome_pc agent status --compact` |
| Linux deb / tarball | `mihome-pc agent status --compact` |
| Windows 绿色版 / 安装版 | 目录里调用 `mihome-agent.cmd status --compact`；等价于 `python38\python.exe -m mihome_pc agent status --compact` |

全局参数写在子命令之后：`--url URL`、`--timeout N`（默认 15 秒）、`--compact`（单行 JSON）、
`--fields a,b`（仅 `devices` / `scenes`）、`--session-home`（共享实例下确认切换当前家庭）。

**关闭插件**：`MIHOME_PC_AGENT_CLI=0`（也接受 `off/false/no/disabled` 和任意大小写）时，
`build_parser()` 不再注册 `agent` 子命令；此时再调用 `mihome-pc agent ...` 会被主 CLI 以
「未知子命令」拒绝并退出 2（不会静默当作成功）。核心命令与网页功能不受影响。

## 2. 输出、退出码与稳定错误码

- 成功：stdout 输出 JSON，退出码 `0`；
- 失败：stdout 为空，stderr 输出**单行结构化 JSON 错误**，退出码非 0。
  `agent` 子树中参数解析失败（缺参数、未知选项）和不带子命令也按同一契约输出 JSON；
- `--compact` 只影响 JSON 排版（单行、无缩进），不改变字段，除非命令另有精简规则（见 §5）。

退出码是固定契约：

| 退出码 | 含义 | `code` |
|---|---|---|
| `0` | 成功 | — |
| `1` | 运行时错误（API / 网络 / 临时服务启动 / 内部错误） | `api_error`、`auth_error`、`not_found`、`timeout`、`network_error`、`service_start_failed`、`internal_error` |
| `2` | 用法或校验错误（请求尚未发出，或共享状态保护拒绝） | `usage_error`、`invalid_url`、`invalid_argument`、`invalid_json`、`endpoint_not_allowed`、`shared_state_blocked` |

`code` 是稳定枚举，写入 `agent schema` 的 `error_codes`：

| `code` | 触发条件 |
|---|---|
| `usage_error` | 参数解析失败、缺少子命令、`--timeout` 非正数等用法错误 |
| `invalid_url` | `--url` 不是无路径/查询/用户信息的 `http://` 回环地址 |
| `invalid_argument` | 方法不是 GET/POST、路径非 `/api/` 开头、`--body`/`--inputs` 非 JSON 对象、非法 `--fields` 等 |
| `invalid_json` | `--body` 或 `--inputs` 不是合法 JSON |
| `endpoint_not_allowed` | `api` 命中了不在白名单中的端点 |
| `shared_state_blocked` | 复用共享实例时未带 `--session-home` 就尝试切换当前家庭 |
| `api_error` | 其他 HTTP 错误（含 400/500）或本地 API 返回非 JSON |
| `auth_error` | HTTP 401/403，或响应体带 `auth` 标志 |
| `not_found` | HTTP 404 |
| `timeout` | HTTP 408/504 或连接超时 |
| `network_error` | 本地 API 不可达或底层套接字错误 |
| `service_start_failed` | 临时回环服务创建、绑定或就绪探测失败 |
| `internal_error` | 未预期异常（`error` 只给异常类型名，不输出内部细节/凭据） |

错误 JSON 示例（运行时错误带 `status`、`path`、`request_id` 等定位信息）：

```json
{"ok":false,"code":"not_found","error":"not found","status":404,"path":"/api/device","request_id":"…"}
```

```json
{"ok":false,"code":"invalid_url","error":"--url host must be loopback (127.0.0.1 / localhost / ::1)"}
```

上述 `code` 列表与退出码映射作为 CLI 契约维护：后续只做**追加**，不随意改名或移除。

## 3. 连接方式、回环校验与临时服务

1. **复用运行实例**：数据目录 `app.lock` 指向的实例能响应 `/api/status` 时直接复用（`shared=true`）；
2. **一次性内嵌服务**：没有运行实例时，CLI 在当前进程内调用
   `create_server(provider=None, host="127.0.0.1", port=0)` 启动临时回环 HTTP 服务：
   - 端口由系统分配（`bind('127.0.0.1', 0)`），并发启动的多个 CLI 不会争抢固定端口；
   - 启动后在 0.5–5 秒（受 `--timeout` 限制）内轮询 `/api/status` 做**就绪探测**，通过后才执行命令；
   - 创建/绑定/就绪失败统一报 `service_start_failed`（退出码 1），不会带着未就绪服务继续请求；
   - `finally` 中执行 `shutdown()`、`server_close()`、`join(timeout=5)` 释放监听端口与插件资源；
   - **不写 `app.lock`**，不弹窗、不启动托盘；临时服务对象与内存中的凭据引用只存在于本次命令，
     命令返回后关闭，CLI 进程退出后由操作系统回收，不跨命令缓存凭据；
3. **显式地址**：`--url http://127.0.0.1:<port>` / `http://localhost:<port>` /
   `http://[::1]:<port>`；显式 `--url` 一律按共享实例对待（家庭切换需 `--session-home`）。

回环判定由 `mihome_pc/netutil.py::is_loopback_host()` 用标准库 `ipaddress` 完成，不做字符串前缀匹配：

- 接受 `localhost`、任意 loopback IPv4/IPv6、IPv4-mapped IPv6 loopback（`::ffff:127.0.0.1`），
  以及带方括号的 `[::1]` 形式（URL/Host 解析后的形态）；
- 拒绝 `127.0.0.1.evil.com`、`localhost.evil.com`、`10.0.0.1`、`::ffff:10.0.0.1`、`0.0.0.0`、
  `::`、十进制/八进制旧式 IP、带区域 ID 的 `::1%lo` 等；
- `--url` 还拒绝非 `http` 协议、路径/查询/片段与用户信息（`user:pass@`）。

**服务端 Host 门禁使用同一个 helper**：`web/server.py` 解析单个 Host 头（含 `[::1]:port` 形式后去括号）
再交给 `is_loopback_host()`，所以不会与 CLI 的校验口径不一致。

### 请求来源标识（审计线索）

Agent CLI 发出的每个 HTTP 请求都固定带：

```http
X-Mihome-Client: agent-cli
```

服务端访问日志追加 `client=<来源>`，例如：

```text
GET /api/devices -> 200 in 42ms client=agent-cli
```

来源值只保留 `[A-Za-z0-9._-]{1,32}`，缺失或非法时记为 `client=web`，避免日志注入。
`api` 命令没有自定义 header 的入口，因此 Agent 不能通过它覆盖这个标识。
说明：这是**审计线索而不是认证**——`X-Mihome-Client` 可被恶意进程伪造，本机 API 的访问控制仍是
`Host`/`Origin`/`Sec-Fetch-Site` 门禁 + 回环绑定。

## 4. 命令与副作用

`side_effects` 值域明确为三档：`read` / `write` / `destructive`。
本轮开放的命令只有 `read` 与 `write`；删除场景、删除房间/消息、解绑设备等不可逆接口**未开放给
Agent**，因此没有命令被标为 `destructive`（`schema` 中保留该枚举值，后续若开放会按此标注）。

| 命令 | 作用 | 副作用 |
|---|---|---|
| `agent status` | 账号/服务状态（版本、`credential_protection` 等） | `read` |
| `agent meta` | 版本、数据目录、插件文案覆盖 | `read` |
| `agent plugins` | 内置插件清单 + 可选桌面/工具插件状态（只读） | `read` |
| `agent devices` | 当前家庭设备列表（支持 >200 台分页；`--limit/--offset/--query/--online-only` 本地过滤分页） | `read` |
| `agent states` | 批刷新并返回设备状态 | `read`（会发云端请求） |
| `agent device <did>` | 单台设备视图（spec 生成的控件与状态） | `read` |
| `agent set <did> <siid> <piid> <value>` | 写设备属性（`value` 按 JSON 解析） | `write` |
| `agent action <did> <siid> <aiid> [--inputs JSON]` | 执行设备动作 | `write` |
| `agent scenes` | 场景/自动化列表 | `read` |
| `agent run-scene <scene_id>` | 执行手动场景 | `write` |
| `agent scene-status <scene_id> <on\|off>` | 启用/停用自动化 | `write` |
| `agent homes` | 家庭列表与当前选择 | `read` |
| `agent select-home <home_id>` | 切换当前家庭（见 §4.1） | `write` |
| `agent messages` | 消息中心最新消息 | `read` |
| `agent api <GET\|POST> <path> [--body JSON]` | 白名单内本机 `/api/` 路由 | 保守标 `write` |
| `agent schema` | 机器可读命令清单（含 `side_effects`、`error_codes`、`exit_codes`、`api_allowlist`、`compact_default_fields`） | `read` |
| `agent mcp [--allow-write]` | 启动 MCP stdio 服务（默认只读；`--allow-write` 开放写入工具） | `write`（默认只暴露只读工具） |

示例：

```bash
mihome-pc agent status --compact
mihome-pc agent devices --compact
mihome-pc agent devices --compact --fields did,name,online
mihome-pc agent devices --compact --limit 20 --offset 0 --online-only
mihome-pc agent devices --compact --query 电视
mihome-pc agent scenes --compact --fields id,name
mihome-pc agent api GET /api/update/status --compact
mihome-pc agent api POST /api/messages/read --body '{}' --compact
mihome-pc agent set <did> 2 1 true --compact
mihome-pc agent select-home <home_id> --session-home --compact
mihome-pc agent mcp                 # MCP stdio，默认只读
mihome-pc agent mcp --allow-write   # 额外开放写入工具
```

Windows 上通过 `mihome-agent.cmd ...` 调用时，启动器用 `%*` 原样透传参数。批处理会把双引号
当参数分隔符，因此 JSON 里的双引号需要转义（含空格的参数本身用引号包住即可）：

```powershell
# PowerShell：内层 JSON 引号用反斜杠转义
mihome-agent.cmd api POST /api/messages/read --body '{\"all\": true}' --compact
mihome-agent.cmd devices --fields 'did, name, online' --compact
```

```bat
rem cmd.exe：同样用反斜杠转义内层引号，外层保留双引号
mihome-agent.cmd api POST /api/messages/read --body "{\"all\": true}" --compact
```

Windows 两个绿色包（win64 / win32）构建后已在本机实测：`schema --compact`、字段含空格的
`--fields "did, name, online"`、含空格 JSON 的 POST、以及非 loopback URL 的退出码 2 +
结构化 stderr 错误均可正常透传。

### 4.1 当前家庭的共享状态保护

切换家庭会改动**运行中实例的全局当前家庭**，会直接影响用户正在使用的网页界面。因此：

- 复用运行实例（通过 `app.lock` 自动发现，或显式 `--url`）时：
  - `agent select-home <id>` 和 `agent api POST /api/home/select` 都默认拒绝，退出码 2、
    `code=shared_state_blocked`（不发送请求、不改动共享状态）；
  - 必须显式带 `--session-home` 表示知情，才允许切换；
- 使用一次性内嵌服务（没有共享 UI）时：允许直接执行 `select-home` / `api POST /api/home/select`；
- `--session-home` 只解除这一项保护，不代表其他命令可以绕过检查；Agent 若只需要读取某家庭的数据，
  应优先读 `homes` / 当前接口返回，不要随意调用切换。

### 4.2 `api` 通用入口的白名单与响应脱敏

`agent api` 是通用透传入口，按**允许列表**放行（新路由默认拒绝，而不是默认放行）：

- **允许的 GET**（20 条）：`/api/status`、`/api/meta`、`/api/plugins`、`/api/devices`、
  `/api/quick-actions`、`/api/states`、`/api/device`、`/api/availability`、`/api/presence`、
  `/api/home-status`、`/api/device/info`、`/api/favorites`、`/api/homes`、`/api/members`、
  `/api/scenes`、`/api/scene/icons`、`/api/messages`、`/api/messages/unread`、
  `/api/messages/device`、`/api/update/status`；
- **允许的 POST**（24 条）：`/api/set`、`/api/action`、`/api/wol`、`/api/wake-tv`、
  `/api/device/rename`、`/api/refresh`、`/api/favorites/toggle`、`/api/home/select`、
  `/api/home/create`、`/api/home/rename`、`/api/room/add`、`/api/room/move`、`/api/room/rename`、
  `/api/scene/run`、`/api/scene/status`、`/api/scene/create`、`/api/scene/update`、
  `/api/scene/reorder`、`/api/scene/icon`、`/api/scene/move`、`/api/automation/clone`、
  `/api/timer/create`、`/api/timer/update`、`/api/messages/read`。

明确**默认拒绝**的类别（包括但不限于）：登出（`/api/logout`）、扫码登录/二维码（`/api/qr*`）、
更新检查/安装/确认（`/api/update/check|install|ack`；只读 `update/status` 允许）、
家庭/房间/定时/消息等删除接口（`/api/home/delete`、`/api/room/delete`、`/api/timer/delete`、
`/api/messages/delete`）、设备解绑、以及**插件启停/生命周期管理**接口。`plugins` 命令本身只读，
不会重启、禁用或卸载核心插件。`api` 的路径必须先以 `/api/` 开头，不能包含 `://` 或 `..`；
POST 不允许带查询串。

**响应脱敏**：所有命令（不只 `api`）的响应都经过 `_Client` 中的递归过滤，键名大小写/下划线/
连字符归一后命中敏感键（`token`、`*token`、`tokens`、`pass_token`、`service_token`、
`ssecurity`、`sessionSecurity`、`password`、`passwd`、`cookie(s)`、`authorization`、
`secret(s)`、`apiKey`、`credential(s)`）的字段值统一替换为 `"[redacted]"`；
字典、列表、元组都递归处理。`credential_protection` 这类非敏感安全状态字段不会被误删。

### 4.3 MCP stdio 服务（`agent mcp`）

同一个 CLI 插件也可作为 **MCP（Model Context Protocol）server** 运行，让支持 MCP 的 Agent
直接发现并调用工具：

```bash
mihome-pc agent mcp                 # 只暴露只读工具
mihome-pc agent mcp --allow-write   # 额外开放写入工具
```

- **传输**：stdio，换行分隔的 JSON-RPC 2.0（UTF-8）。stdout 只写协议消息，日志写 stderr/文件；
  参数错误在进程启动阶段按 CLI 约定输出到 stderr。
- **协议版本**：支持 `2025-06-18`、`2025-03-26`、`2024-11-05`；`initialize` 按客户端请求协商，
  声明 `tools` 能力（`listChanged: false`）。
- **方法**：`initialize`、`tools/list`、`tools/call`、`ping`；通知（无 `id`）不返回响应。
  无效 JSON 返回 `-32700`，未知方法 `-32601`，未初始化 `-32002`，参数/未知工具 `-32602`。
- **安全默认值**：默认只提供只读工具；启动时加 `--allow-write` 才会列出并接受写入工具。
  工具 `annotations` 提供 `readOnlyHint` / `destructiveHint` / `idempotentHint` / `openWorldHint`，
  但这些只是给客户端的提示，真正的开关在服务端（默认不暴露写工具）。
- **复用现有边界**：所有工具经同一个本地 API 客户端调用，沿用白名单端点、响应脱敏、
  `X-Mihome-Client: agent-cli` 审计和稳定错误码。工具执行失败返回 `isError: true`，`content[0].text`
  是 `{ok:false,code,error,...}` JSON；协议层错误用 JSON-RPC `error`。
- **不暴露通用 `api` 工具**；其他白名单接口请用 CLI 的 `agent api`。`mihome_select_home` 在共享
  实例上必须传 `confirm_shared_state: true`（等价 CLI 的 `--session-home`）。
- **会话生命周期**：一个 MCP 会话只持有**一个**本地 API 客户端——有运行实例就复用；
  没有则为整个会话启动一个临时内嵌服务，stdin 关闭/退出时释放，不写 `app.lock`。
- **依赖**：传输层仍用标准库实现（Windows 包内嵌 Python 3.8 可直接运行），
  `dependencies` 保持空；按新的可选插件规则，后续可再引入第三方依赖。

**工具清单**（`tools/list` 的权威结果）：

| 工具 | 读/写 | 参数与说明 |
|---|---|---|
| `mihome_status` | 只读 | 账号/服务状态、版本、凭据保护 |
| `mihome_meta` | 只读 | 版本、数据目录、插件文案覆盖 |
| `mihome_plugins` | 只读 | 插件清单与可选插件平台/依赖 |
| `mihome_devices` | 只读 | `fields`、`limit`、`offset`、`query`、`online_only`；默认投影 `did/name/online` |
| `mihome_device` | 只读 | `did`；单台设备视图 |
| `mihome_states` | 只读 | 批刷新并返回设备状态 |
| `mihome_scenes` | 只读 | `fields`；默认投影 `id/name/enabled` |
| `mihome_homes` | 只读 | 家庭列表与当前选择 |
| `mihome_messages` | 只读 | 消息中心最新消息 |
| `mihome_update_status` | 只读 | 更新状态（不安装/不确认） |
| `mihome_set_property` | 写入 | `did`、`siid`、`piid`、`value` |
| `mihome_action` | 写入 | `did`、`siid`、`aiid`，可选 `inputs` 对象 |
| `mihome_run_scene` | 写入 | `scene_id` |
| `mihome_scene_status` | 写入 | `scene_id`、`enable`（布尔） |
| `mihome_select_home` | 写入 | `home_id`；共享实例需 `confirm_shared_state: true` |
| `mihome_messages_read` | 写入 | 把当前家庭消息标记为已读 |

客户端配置示例（通用形态；Windows 可把 command 换成 `cmd`、args 换成
`["/c", "C:\\path\\to\\mihome-agent.cmd", "mcp"]`；Windows 启动器已自带 `agent` 子命令）：

```json
{
  "mcpServers": {
    "mihome-pc": {
      "command": "mihome-pc",
      "args": ["agent", "mcp"]
    }
  }
}
```

需要写入时在 args 末尾追加 `"--allow-write"`。不要把带 `--allow-write` 的 stdio 会话暴露给
不受信任的客户端；本机 MCP stdio 没有额外的认证层。

### 4.4 玩法由用户 / AI Agent 自行探索组合

CLI 与 MCP 提供的是**基础读写和控制原语**（读设备能力、设置属性、执行动作、运行场景、白名单
`api`、MCP tools），**不是固定场景库**。客户端不内置“呼吸灯”“任务完成闪一下”这类玩法；
用户自己的 AI Agent 可以根据设备能力自由组合。客户端会在 `agent schema` 的 `composition`
字段、MCP `initialize.instructions` 与扩展页插件描述中明确提示这一点。

建议的探索流程：

1. `agent schema` 了解命令、副作用与错误码；
2. `agent devices` 找到目标设备，`agent device <did>` 读取 spec 生成的控件、量纲、范围和
   `state` 当前值；
3. 根据**该设备实际拥有的属性**设计组合，不要假设每盏灯都有 RGB、色温或相同范围；
4. 写入前记录原始状态（开关、亮度、色温等），用 `try/finally` 等方式确保中断时也恢复；
5. 执行后回读设备状态（必要时 `agent api POST /api/refresh` 或重新读取设备视图）确认结果；
6. 写入工具在 MCP 中必须显式 `--allow-write`；Agent 不得自行启停插件或调用未开放的管理接口。

典型组合示例（实际属性和取值以 `agent device` 为准）：

- **呼吸灯**：固定色温，对亮度按时间序列做低→高→低的渐变（例如 2.5 秒一个来回、约 5 秒），
  结束后恢复原亮度；本次在 `yeelink.light.mbulb3` 上已实测过该组合。
- **任务状态灯**：用亮度/色温组合表达“完成/思考中/等待确认/异常”，或短促开关闪烁表示告警；
  结束后恢复原状态或进入约定的空闲态。
- **场景联动**：`agent run-scene` 执行已有手动场景，或用 `agent action` 调用设备 spec 中的动作；
  没有对应能力时不要自行拼造协议帧。
- **只读取证**：`agent devices/device/states` 或 MCP 只读工具先观察，再决定是否写。

边界：

- 组合玩法产生的连续写入由 Agent 自行负责节奏、失败处理和恢复；CLI 不会自动回滚每次写入；
- 设备离线、拒绝（返回 `ok:false`/非成功 code）或能力不存在时，应停止并如实报告，不要重复无效写入；
- 蓝牙/灯光等只读检查与基础控制是两回事：蓝牙插件当前不提供配对/配网/添加设备，也不提供
  泛化 GATT 写入或米家 BLE 直接控制；
- 设备写操作需要用户授权；共享运行实例上的 `select-home` 需显式确认，不能用来“顺手”切换用户 UI。

## 5. `--compact` 与 `--fields` 精简

单行 JSON 解决的是排版；设备/场景较多时还要减少上下文占用：

- **设备列表过滤/分页**：`agent devices` 支持 `--limit N`、`--offset N`、`--query TEXT`
  （匹配 `did`/`name`/`model`/`home_name`/`room`，不区分大小写）、`--online-only`。
  处理顺序是：过滤 → offset → limit → 字段投影。使用其中任一选项时，输出带
  `count`、`total`（过滤后总数）、`offset`、`limit`（未指定时为 `null`）、`has_more`、`devices`；
  `--limit <= 0` 或 `--offset < 0` 报 `invalid_argument`（退出 2），且不会发出请求。
- `agent devices --compact`：默认只投影 `did` / `name` / `online`，输出
  `{"count": N, "devices": [...]}`；若服务端给出 `devices_warning`，输出中增加
  `"warning": "…"`；
- `agent scenes --compact`：把 `scenes` / `automations` 列表项默认投影为
  `id` / `name` / `enabled`，并保留 `home`、`voice_count` 等标量字段；
- `--fields a,b,c`：对 `devices` / `scenes` **覆盖**默认投影（无论是否 `--compact`）；
  不存在的字段输出为 `null`，不会临时触发额外请求；
- `status` / `meta` / `schema` 等小输出不做字段裁剪，`--compact` 只去掉缩进；
- 不加 `--compact`、不加 `--fields` 且不使用设备列表过滤/分页选项时，`devices` / `scenes`
  返回完整原始响应（保持旧行为）。

### 设备分页警告

设备列表按 `has_more` / `next_start_did` 自动翻页（按 `did` 去重，兼容旧单页响应）。
为避免 Agent 把部分数据当成全量：

- 达到页数上限（100 页）、`has_more` 为真但游标缺失/重复/为空页、或客户端不支持分页时，
  Provider 会记录 `devices_warning`；
- `/api/devices` 响应带 `devices_warning` 字段；`agent devices --compact` /
  `--fields` 精简输出把它带成 `warning`；
- 游标指向已删除设备时，若服务端返回空页且仍标 `has_more`，会停止并给出上述警告；
  若服务端返回 `has_more=false`，则视为已到末页，不产生警告；
- 真实账号目前 15 台（`has_more=false`），**超过 200 台的真机账号尚未实测**；本机以 260 台跨页
  夹具与重复/缺失/空页游标测试覆盖。

## 6. 安全边界与已知限制

- CLI **不读取** `credentials.json`、不打印 `pass_token` / `service_token` / `ssecurity`；
  只访问本机 HTTP API，因此受 `ProviderView`（仅转发 Provider 公开方法）与 HTTP 门禁约束；
- 本机回环绑定 + `ipaddress` 判定只防误连与 DNS 重绑定类问题，**不是**对同用户恶意进程的沙箱：
  能在本机运行 Python/命令的程序本来就能读同一用户的数据；
- `api` 白名单、响应脱敏和副作用标注是减少误用/泄露的防护层，不把 Agent 变成拥有独立账号权限的主体；
- MCP 服务默认只读，写入工具必须由启动参数 `--allow-write` 显式打开；不要用
  `--allow-write` 启动后把 stdio 交给不可信客户端。工具 annotations 不是权限控制，服务端按启动
  参数过滤工具清单并拒绝调用未开放的工具。
- 写操作（`set` / `action` / `run-scene` / `scene-status` / `select-home` / 部分 `api POST`）
  会改变真实设备或本地配置；Agent 应先读后写，检查返回的 `ok`/`code`，测试时使用隔离数据目录
  `MIHOME_PC_HOME=/tmp/mihome-agent-test`（无凭据时自动演示模式，不碰真实账号）；
- 插件延迟/异常不会破坏核心 CLI：`optional_cli_plugins()` 的加载与 `register()` 都有异常隔离；
- `X-Mihome-Client` 是可伪造的审计标记，不是认证凭据。

## 7. 包与测试

- 插件实现：`mihome_pc/plugins/agent_cli.py`、`mihome_pc/plugins/agent_mcp.py`（MCP stdio server）；
  网络 helper：`mihome_pc/netutil.py`；
  审计日志与 Host 门禁：`mihome_pc/web/server.py`；CLI 注册入口：`mihome_pc/cli.py`
  的 `build_parser()`（通过 `plugins.optional_cli_plugins()` 加载）；
- Windows 包内附 `mihome-agent.cmd`（参数用 `%*` 原样透传）；Linux 复用 `mihome-pc` 启动器的子命令；
- 测试：`tests/test_agent_cli.py` 覆盖可选插件注册与异常隔离、环境禁用、回环 helper 与服务端 Host
  门禁、各命令、`--compact` 单行与字段投影、`schema` 结构、错误码与退出码、网络/服务启动失败、
  共享家庭保护、审计日志与不可覆盖、响应脱敏、内嵌模式不写 `app.lock`、设备列表过滤/分页；
  `tests/test_agent_mcp.py` 覆盖 MCP 握手、协议版本、工具清单、默认只读与 `--allow-write`、
  共享家庭确认、参数校验、JSON-RPC 错误与 `agent mcp` 不在 stdout 输出普通 JSON；
  `tests/test_device_pagination.py` 覆盖 260 台跨页、重复/缺失/空页游标、页数上限与警告暴露；
  `tests/test_log_redaction.py` 覆盖无 handler 时不经 `lastResort` 泄漏原始异常。
