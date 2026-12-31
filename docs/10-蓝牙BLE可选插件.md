# 蓝牙 BLE 工具（可选插件）

可选工具插件 `bluetooth`（`mihome_pc/plugins/bluetooth_cli.py`）：在 **Windows 10/11** 或
**Linux（BlueZ）** 上查看蓝牙适配器、被动扫描 BLE 广播、列出已知 BLE 设备，并对指定地址
做只读 GATT 服务/特征枚举。

它是**只读诊断与发现工具**：

- **不配对、不绑定、不配网、不提供添加设备**——当前版本边界；未来若扩展到本机添加非米家设备，另行设计；
- **不写任何 GATT 特征值，也不读取特征值**，只列出服务/特征 UUID 与属性；
- 不提供米家设备的直接控制。蓝牙“直接控制”仍需要具体设备的 GATT 协议/加密帧证据（见 §5）。

## 0. 默认不安装、不启用；启用后热生效

新装或升级到本版本后，所有可选插件（包括蓝牙）在「扩展与更新」→「插件管理」里都是
“未安装”。请先点 **安装**，再点 **启用**：

- 启用后下一次 `mihome-pc bluetooth ...` / Windows `mihome-bluetooth.cmd ...` 调用立即生效，
  **不需要重启应用**；
- 停用/卸载后下一次调用立即不可用（应用仍在运行时也无需重启）；
- 状态保存在数据目录 `optional-plugins.json`，升级不会自动把新可选插件设为已安装/已启用。

## 1. 平台与依赖（按可选插件规则）

| 字段 | 值 |
|---|---|
| 插件 id | `bluetooth` |
| 平台 | **Windows 10/11**、**Linux** |
| 不支持 | Windows 7、Windows 8/8.1、macOS |
| 依赖（Windows） | PowerShell 5.1 + WinRT BLE API（系统自带） |
| 依赖（Linux） | BlueZ 的 `bluetoothctl` 与 `busctl`（系统包，Kubuntu/Plasma 默认有） |
| 第三方 Python 包 | 无（Windows 包内嵌 Python 3.8 可直接运行） |
| 禁用开关 | `MIHOME_PC_BLUETOOTH=0`（也接受 `off/false/no/disabled`） |

依赖与平台信息已通过 `/api/plugins` 的 `optional_tool_plugins` 暴露，扩展与更新页面显示系统要求。
在共享运行实例下，`MIHOME_PC_BLUETOOTH` / `MIHOME_PC_TRAY` 等环境变量要设在**服务进程**启动时；
只写在一次 CLI 调用前不会改变已经运行的服务端状态。

## 2. 命令

| 命令 | 作用 | 副作用 |
|---|---|---|
| `bluetooth status` | 适配器状态：Windows 返回 `radio_access` / `bluetooth_radios` / `bluetooth_available`；Linux 返回 `backend=bluez` 与适配器 `Powered` 状态 | 只读 |
| `bluetooth scan [--seconds N] [--raw] [--timeout T]` | 被动扫描 BLE 广播（默认 8 秒，1–60 秒）；按 RSSI 从强到弱排序 | 只读监听（不连接、不写入） |
| `bluetooth known [--timeout T]` | 列出已知 BLE 设备（Windows：DeviceInformation；Linux：BlueZ 已缓存设备）；可能较慢，默认超时 45 秒 | 只读枚举 |
| `bluetooth inspect <address> [--timeout T]` | 只读枚举 GATT 服务/特征（UUID、属性、描述）；Windows 会建立连接做服务发现；Linux 只读取 BlueZ 已解析的服务，**不自动连接/配对** | 只读 |

每个子命令都支持 `--compact`（单行 JSON）。Windows 绿色包/安装版附带
`mihome-bluetooth.cmd`（等价于 `python38\python.exe -m mihome_pc bluetooth …`）；Linux 使用
`mihome-pc bluetooth ...`。

退出码：`0` 成功；`1` 蓝牙/后端/设备错误；`2` 用法或地址校验错误。错误输出为 stderr 的
结构化 JSON（`{"ok":false,"code":...,"error":...,"action":...}`）。
常见 `code`：`usage_error`、`invalid_argument`、`backend_missing`、`backend_failed`、`timeout`、
`status_failed`、`scan_failed`、`known_failed`、`device_not_found`、`gatt_failed`、
`gatt_unavailable`、`invalid_address`、`internal_error`。

## 3. 示例

```bash
# 启用插件后（扩展与更新 → 插件管理 → 安装 → 启用）
mihome-pc bluetooth status --compact
mihome-pc bluetooth scan --seconds 10 --compact
mihome-pc bluetooth scan --seconds 10 --raw --compact
mihome-pc bluetooth known --compact
mihome-pc bluetooth inspect AA:BB:CC:DD:EE:FF --compact
```

Windows 包目录中可用 `mihome-bluetooth.cmd status --compact` 等；PowerShell 直接调用 `.cmd`
时，带空格/引号的参数请按批处理转义规则处理。

`scan` 每台设备字段：

```json
{
  "address": "02:00:00:00:00:01",
  "address_type": "Public",
  "name": "电视",
  "rssi": -71,
  "seen_count": 4,
  "service_uuids": [],
  "manufacturer_data": [{"company_id": 911, "data_hex": "0a10ad0501020304"}],
  "service_data": [],
  "advertisement_type": "ConnectableUndirected"
}
```

- Windows 的 `--raw` 额外保留原始 `data_sections: [{type, hex}]`；`service_data` 解码 16-bit
  AD type `0x16`，32/128-bit 服务数据保留在原始 AD 段。
- Linux 通过 BlueZ D-Bus 只能拿到已解析字段（没有原始 AD 段）；`seen_count` 是扫描期间轮询
  观察到该地址的次数；`--raw` 在 Linux 上没有额外字段。
- `known` 的返回项包含设备标识 `id`（Linux 还有 BlueZ 属性里的地址/名称/RSSI 等），能解析地址时
  附带 `address`；`enabled` 是 Windows DeviceInformation 的状态，不代表可配对。
- 同场无广播设备时 `count` 可以是 0，这是有效结果，不是错误。

## 4. 实现与边界

- **Windows**：`mihome_pc/plugins/ble_winrt.ps1`（ASCII-only PowerShell，输出单行 base64 UTF-8 JSON，
  避免控制台代码页把中文设备名弄乱）；Python `subprocess` 调用并在超时后结束子进程。
  `scan` 用 `BluetoothLEAdvertisementWatcher`（Active）只监听广播；`inspect` 用
  `BluetoothLEDevice.FromBluetoothAddressAsync` + `GetGattServicesAsync` /
  `GetCharacteristicsAsync`，**不调用** `ReadValueAsync` / `WriteValueAsync`。
- **Linux**：`mihome_pc/plugins/ble_linux.py`；`bluetoothctl --timeout N scan on` 只负责开启扫描，
  同时用 `busctl --json=short --system call org.bluez ... GetManagedObjects` 轮询
  `org.bluez.Device1` 的广播字段（含 ManufacturerData / ServiceData / UUIDs / RSSI）。
  `status` 读取 `org.bluez.Adapter1.Powered`。`inspect` 只读取 BlueZ 已暴露的
  `GattService1` / `GattCharacteristic1` 对象，**不调用** Device1.Connect，因此不会触发配对；
  未连接/未完成服务发现的设备返回 `gatt_unavailable`。Linux 下 `bluetoothctl scan` 使用非 root
  用户权限（与笔记本此前实测一致）。
- 该插件不读取米家凭据、不访问小米云、不依赖登录。

## 5. 为什么首版不提供“直接控制蓝牙设备”

仓库现有逆向证据（`docs/03-现状与待办.md`、`docs/ble-笔记本任务.md` 与 BLE 广播抓取材料）表明：

- 米家电视待机广播是 MiBeacon 身份帧（厂商 ID `0x038F`，载荷含产品 ID / 随机数 / MIC），
  **不含开机指令**；GATT 服务与控制帧当时未抓到。
- 控制链路还涉及 `libblecipher.so` 的加密原语与具体设备的 GATT 特征/帧格式；没有目标设备的
  实测证据就写“控制命令”只能是猜测，可能控制错设备或写到错误特征。
- 因此本插件先提供可验证的只读发现/GATT 检查，以及 `--raw` 原始广播采集，为后续协议研究提供基础。
  将来若拿到**具体型号**的 GATT 服务、帧格式与加密验证证据，再以显式、按型号限定的方式加入控制命令；
  当前不会提供泛化的 GATT 写入开关，也不在本范围加入配对/配网/添加设备（未来本机非米家设备另议）。

## 6. 测试与验证

- `tests/test_bluetooth_cli.py`：平台/依赖声明与可用性、`MIHOME_PC_BLUETOOTH=0`、JSON/退出码、
  `status`、`scan` 排序与 Service Data 解码、`--raw`、`known` 地址解析、非法地址/秒数不调用后端、
  argparse 结构化错误、后端错误映射、Linux 后端路由。
- `tests/test_ble_linux.py`：BlueZ `GetManagedObjects` 解析（状态/设备字段/厂商数据/ServiceData）、
  扫描时 `bluetoothctl` 与 D-Bus 轮询、GATT 服务枚举、未解析服务返回 `gatt_unavailable`、
  不存在设备返回 `device_not_found`。
- `tests/test_plugin_manager.py` 与 `tests/test_plugins.py`：可选插件默认未安装/未启用、
  安装/启用/停用/卸载持久化、`/api/plugins/manage`、工具插件热生效与桌面插件运行时回滚。
- Windows 本机已实测：`status`（蓝牙适配器 `radio_access=Allowed`、`bluetooth_available=true`）、
  `known`（2 台已知 BLE 设备）、`scan --seconds 4` 返回 `count=0`（当时周围无广播设备）、
  不存在地址 `inspect` 返回 `device_not_found`（退出 1）。
- Linux 真机（L490）已复验：`status`（`backend=bluez`、`bluetooth_available=true`）、
  `scan --seconds 8`（12 台设备，其中 1 台 `rssi=null` 正常排序、不再抛异常）、
  `known`（`backend=bluez`）；对未连接设备 `inspect` 返回 `gatt_unavailable`（符合边界）。
- **仍未实测**：真实设备的 GATT 连接/服务枚举/写入（未擅自连接用户的已配对设备）；Windows 7/8 明确不支持。
