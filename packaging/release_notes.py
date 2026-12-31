"""Write ``dist/\u53d1\u5e03\u8bf4\u660e-<version>.md`` for a release.

The file is what a fork user sees next to the artifacts: which file to take,
how to install it, the sha256 to check, and what is *not* implemented.
Everything except the hashing is a pure function so it can be tested offline.
"""
import hashlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

KNOWN_LIMITS = (
    "自动化：可以看/启停/改名/改动作，但**新建任意触发**还不行（服务端要 spec-scene 的 sc_id）。",
    "添加设备：当前不做（扫码配网、配对、绑定新设备均不提供；未来可能考虑本机添加非米家设备）。",
    "消息：没有常驻长连接，未读数每 45 秒轮询一次，不是实时推送。",
    "固件升级：只显示当前版本，不提供刷机。",
    "Win7：0.7.36 已在 Win7 SP1 x64／x86 虚拟机完成 Demo 实测（裸系统需先装 UCRT）；"
    "真实账号与设备、Chrome 109 未验证，详见 docs/win7-sp1-compatibility.md。",
)

# 每个版本在说明顶部写「为什么升级」；没有条目的版本就跳过这段。
HIGHLIGHTS = {
    "0.8.0-rc.3": (
        "账号凭据改为 Windows 当前用户 DPAPI 加密存储，旧版明文首次读取自动迁移；"
        "续期保留轮换的 pass_token；Linux 目录 0700 / 文件 0600。",
        "新增客户端内自动更新：从版本号或「账号与同步」进入，先看更新内容再确认；"
        "下载后 SHA-256 校验，自动替换、重启并提示更新完毕，失败自动回滚。",
        "侧边栏品牌旁常驻版本号，发现新版本时高亮提示。",
        "Linux 新增可选托盘插件（AppIndicator/StatusNotifierItem）：系统有 PyGObject + "
        "Ayatana AppIndicator 时显示托盘菜单，缺失或无图形会话时自动回退无界面模式。",
        "新增可选 AI Agent CLI 插件（mihome-pc agent / Windows mihome-agent.cmd）："
        "JSON 输出、稳定错误码、--compact/--fields 精简、设备过滤分页、MCP stdio（默认只读，"
        "--allow-write 开放写入）、本机回环 API；api 白名单与响应脱敏，"
        "select-home 在共享实例需 --session-home，不接触米家 token；"
        "该可选插件不支持 Windows 7（支持 Windows 10/11 与 Linux）。",
        "新增可选蓝牙 BLE 只读工具插件（Windows 10/11 用 WinRT，Linux 用 BlueZ "
        "bluetoothctl + busctl；Windows 入口 mihome-bluetooth.cmd）：适配器状态、"
        "被动广播扫描、已知设备与 GATT 服务检查；当前不配对、不写入、不提供添加设备。",
        "可选插件（Agent CLI / 蓝牙 / Linux 托盘）默认不安装、不启用；在「扩展与更新」先安装"
        "再启用，启用即热生效（CLI/MCP 下次调用可用，Linux 托盘子进程立即启动/停止，无需重启）。",
        "新增「扩展与更新」独立页面：客户端更新先看说明再确认，下载后 SHA-256 校验；"
        "插件管理支持内置能力插件总览与可选插件的安装/启用/停用/卸载（启用后热生效）。",
    ),
    "0.8.0-rc.1": (
        "0.8.0 首个候选版本：汇总多家庭、常用设备页（默认首页）、官方快捷操作卡片和参数精确微调。",
        "候选版本用于发布前验证；正式 0.8.0 将在确认多家庭切换、常用卡片、滑条微调后给出。",
    ),
    "0.7.48": (
        "参数微调：滑条旁增加精确数值输入和 -/+ 步进按钮，亮度、色温、温度等不必再靠拖动对准。",
        "常用设备的快捷卡片同样支持精确输入；时间类参数改为时间输入框。",
    ),
    "0.7.47": (
        "新增「常用设备」页并作为默认首页：星标加入常用，页面集中显示常用设备的快捷操作卡片。",
        "接入官方 MIoT 卡片配置：空调/灯光/音箱/暖风机等可直接操作开关、模式、温度和滑块；"
        "配置仅本机缓存，不随包发布。",
    ),
    "0.7.46": (
        "新增多家庭：独立「家庭」页支持切换、新建、重命名、删除自己创建的家庭。",
        "设备列表按当前家庭过滤；消息按家庭分组，全部已读按家庭提交。",
    ),
    "0.7.45": (
        "优化首页加载：设备卡片先出现，状态通过批量 prop/get 一次回填。",
        "首页/场景/消息加载时显示骨架屏；页面与弹窗切换加入淡入过渡动画。",
    ),
    "0.7.44": (
        "修复电视遥控面板：静音后图标不可见，音量/方向等遥控键点了没有反应。",
        "遥控动作从 spec 按需解析后下发；静音按钮和音量读数随轮询即时更新。",
    ),
    "0.7.43": (
        "修复 serviceToken 过期后设备列表变空、界面仍显示「已登录」的问题。",
        "自动用 passToken 续期并重试原请求；凭据文件同步更新，无需手动刷新或重启。",
    ),
    "0.7.42": (
        "修复扫码登录 Cookie 合并：deviceId/uLocale 不再阻断 CookieJar 中的 "
        "passToken、userId 等会话 Cookie。",
        "支持读取 302 中间响应写入 CookieJar 的 serviceToken；旧 location 换取失败时"
        "通过 serviceLogin 回退一次。",
        "真实扫码、凭据保存与刷新、刷新前后设备列表加载均已实测通过。",
    ),
    "0.7.41": (
        "日志脱敏安全修复：崩溃文件、stderr 与 Windows 启动回溯统一过滤，"
        "report 对旧日志二次脱敏。",
        "补齐真实 token 别名、登录 ticket、短密钥、单引号/转义 JSON 与 Bearer 变体；"
        "建议 0.7.40 用户升级。",
    ),
    "0.7.40": (
        "统一日志与诊断层：请求 ID 三处同值、密钥脱敏、失败弹框升级诊断框、"
        "report 诊断包、stop 留痕。",
        "并入 0.7.39 的 deb 打包修复（目录条目/权限/控制字段）与 Linux 菜单图标、"
        "tarball 桌面集成。",
        "产物文件名改用 pc-controller 前缀；界面与图标沿用 0.7.38 的 PC 控制端原创品牌，"
        "许可证仍为 PolyForm Noncommercial 1.0.0。",
    ),
    "0.7.38": (
        "去除米家标识并换用原创 Logo，界面、托盘和系统入口统一为「PC 控制端」。",
        "自 0.7.38 起采用 PolyForm Noncommercial 1.0.0；0.7.37 及更早版本仍适用 MIT。",
        "增加全平台受限数据打包硬阻断；新许可证、旧 MIT 与第三方说明均随包分发。",
    ),
    "0.7.37": (
        "修复 issue #1：新装用户扫码登录成功后仍停在演示模式。"
        "0.7.36 及以前的进程只在启动时读一次凭据，必须重启程序才生效；现在扫码确认后自动切换，"
        "也不用再手动刷新。",
        "新增「账号与同步」→「退出登录」：只删本机凭据，不影响手机上的米家 App，"
        "退出后立刻回到演示模式，可直接换账号。",
        "扫码后的账号与设备加载过程现在有独立过渡页，进度和错误可见，失败可直接重试；"
        "Windows 安装器支持保留数据的覆盖升级。",
    ),
}


def _human(size):
    for unit in ("B", "KB", "MB"):
        if size < 1024 or unit == "MB":
            return ("%d %s" % (size, unit)) if unit == "B" else ("%.1f %s" % (size, unit))
        size /= 1024.0
    return "%d B" % size


def digest(path):
    """sha256 of one file, chunked so a 9 MB zip is fine."""
    sha = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            sha.update(chunk)
    return sha.hexdigest()


def collect(dist_dir, version):
    """``[(name, size, sha256)]`` for the artifacts of this version."""
    if not os.path.isdir(dist_dir):
        return []
    found = []
    for name in sorted(os.listdir(dist_dir)):
        if not name.startswith(("pc-controller", "mihome-pc")) or version not in name:
            continue
        path = os.path.join(dist_dir, name)
        if not os.path.isfile(path):
            continue
        found.append((name, os.path.getsize(path), digest(path)))
    return found


def render(version, entries, limits=KNOWN_LIMITS, highlights=None):
    """The release note as markdown."""
    if highlights is None:
        highlights = HIGHLIGHTS.get(version, ())
    lines = [
        "# PC \u63a7\u5236\u7aef %s \u53d1\u5e03\u8bf4\u660e" % version,
        "",
    ]
    if highlights:
        lines += ["## \u672c\u6b21\u91cd\u70b9", ""]
        lines += ["* " + item for item in highlights]
        lines.append("")
    lines += [
        ("\u672c\u6b21\u53d1\u5e03\u5305\u542b\u4e0b\u9762\u8fd9\u4e9b\u6587\u4ef6"
         "\uff08sha256 \u53ef\u7528\u4e8e\u6821\u9a8c\u4e0b\u8f7d"
         "\u662f\u5426\u5b8c\u6574\uff09\uff1a"),
        "",
        "| \u6587\u4ef6 | \u5927\u5c0f | sha256 |",
        "|---|---|---|",
    ]
    for name, size, sha in entries:
        lines.append("| `%s` | %s | `%s` |" % (name, _human(size), sha))
    if not entries:
        lines.append("| \uff08\u6ca1\u627e\u5230\u4ea7\u7269\uff0c"
                     "\u5148\u8dd1 build_win.py / build_deb.py\uff09 | \u2014 | \u2014 |")
    lines += [
        "",
        "## Windows\uff08\u7eff\u8272\u7248\uff09",
        "",
        "1. \u89e3\u538b `pc-controller-%s-portable-win64.zip`\uff1b" % version,
        ("2. \u53cc\u51fb `mihome.vbs`\uff08\u6216 "
         "`\u5b89\u88c5\u5230\u684c\u9762.cmd` \u5efa\u5feb\u6377\u65b9\u5f0f\uff09\uff1b"),
        "3. \u7ec6\u8282\u770b\u76ee\u5f55\u91cc\u7684 `\u4f7f\u7528\u987b\u77e5.txt`\u3002",
        "",
        "## Windows\uff08\u5b89\u88c5\u7248\uff09",
        "",
        "`powershell -ExecutionPolicy Bypass -File install.ps1`\uff1b\u5b89\u5230",
        "`%LOCALAPPDATA%\\Programs\\MiHomePC`\uff0c\u684c\u9762\u4e0e\u5f00\u59cb\u83dc\u5355\u4f1a\u6709\u5feb\u6377\u65b9\u5f0f\uff0c\u5e26\u5378\u8f7d\u811a\u672c\u3002",
        "",
        "## 从旧版升级",
        "",
        "**安装版**：退出旧程序，解压新版并双击 `安装到桌面.cmd`，无需先卸载。"
        "安装器只结束米家自己的进程，先暂存完整新版再替换；失败会恢复旧版。"
        "标准用户数据、登录凭据和缓存均保留，通常不需要重新扫码。",
        "",
        "**绿色版**：退出旧程序，把新版解压到新目录，将旧目录的整个 `data` 文件夹复制到新版目录。"
        "确认新版数据正常后再删除旧目录；升级前建议额外备份 `data`。",
        "",
        "## Linux",
        "",
        ("`sudo dpkg -i pc-controller_%s_all.deb`\uff0c\u6216\u76f4\u63a5\u89e3\u538b"
         % version),
        ("`pc-controller-%s-linux.tar.gz` \u8fd0\u884c"
         "\uff08\u9700\u7cfb\u7edf Python 3.8+\uff09\u3002" % version),
        "",
        "## \u672c\u7248\u672c\u6ca1\u505a\u7684\u4e8b\uff08\u5148\u8bf4\u6e05\u695a\uff09",
        "",
    ]
    lines += ["* " + item for item in limits]
    lines += [
        "",
        ("\u5b8c\u6574\u53d8\u66f4\u89c1 CHANGELOG.md\uff0c"
         "\u529f\u80fd\u77e9\u9635\u89c1 docs/04-\u529f\u80fd\u5bf9\u7167.md\u3002"),
        "",
    ]
    return "\n".join(lines)


def main():
    sys.path.insert(0, ROOT)
    from mihome_pc import VERSION

    dist = os.path.join(ROOT, "dist")
    entries = collect(dist, VERSION)
    text = render(VERSION, entries)
    out = os.path.join(dist, "\u53d1\u5e03\u8bf4\u660e-%s.md" % VERSION)
    os.makedirs(dist, exist_ok=True)
    with open(out, "w", encoding="utf-8") as handle:
        handle.write(text)
    print("wrote %s (%d artifacts)" % (out, len(entries)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
