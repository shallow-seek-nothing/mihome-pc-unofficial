"""In-app self-update for packaged builds (standard library only).

Flow
----
1. ``check()`` asks the GitHub Releases API for releases and compares their
   versions with the running one.  The newest suitable asset for this platform
   (64/32-bit Windows zip, Linux tar.gz) becomes the update candidate.
2. The UI shows the release notes and asks the user to confirm.
3. ``start_install()`` downloads the asset, requires and verifies its SHA-256
   (from the release body, the GitHub asset digest or a SHA256SUMS asset),
   extracts it safely into a sibling staging directory, writes a restart marker
   and spawns a tiny detached helper script (PowerShell on Windows, /bin/sh on
   Linux).
4. The current process exits; the helper swaps the staged directory in (keeps
   ``data``/``logs`` for portable installs), starts the new version with the
   same port and ``--no-browser``, and records the result.  The already-open
   page reconnects to the restarted server and shows "update complete".

Everything here is dependency-free and Python 3.8 compatible.  The helper
scripts are embedded as ASCII-only templates so they survive any code page.
"""
import contextlib
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from urllib.parse import urlsplit

__all__ = [
    "UpdateError", "UpdateManager", "parse_version", "compare_versions",
    "is_prerelease", "check_release", "extract_windows_zip",
    "extract_linux_tar", "download_asset", "fetch_releases",
    "sha_from_asset", "sha_from_body", "parse_checksums",
    "resolve_expected_sha256",
]

REPO = "shallow-seek-nothing/mihome-pc-unofficial"
DEFAULT_FEED = (
    "https://api.github.com/repos/%s/releases?per_page=30" % REPO)
USER_AGENT = "pc-controller-updater/1.0"
MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024
MAX_EXTRACTED_BYTES = 512 * 1024 * 1024
CHECK_TTL = 6 * 3600
_HEX64 = re.compile(r"^[0-9a-fA-F]{64}$")
_VERSION_RE = re.compile(
    r"^v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$")


class UpdateError(Exception):
    """A user-presentable update failure (message is safe to show)."""


# --------------------------------------------------------------------------
# Versions
# --------------------------------------------------------------------------

def parse_version(text):
    """``"v0.8.0-rc.2"`` -> ``((0, 8, 0), "rc.2")``; None when invalid."""
    match = _VERSION_RE.match((text or "").strip())
    if not match:
        return None
    numbers = tuple(int(part) for part in match.group(1).split("."))
    return numbers, match.group(2)


def is_prerelease(text):
    parsed = parse_version(text)
    return bool(parsed and parsed[1])


def _compare_identifiers(left, right):
    left_parts = left.split(".") if left else []
    right_parts = right.split(".") if right else []
    for a, b in zip(left_parts, right_parts):
        if a == b:
            continue
        a_num = a.isdigit()
        b_num = b.isdigit()
        if a_num and b_num:
            return -1 if int(a) < int(b) else 1
        if a_num != b_num:
            # Numeric identifiers have lower precedence than alphanumeric.
            return -1 if a_num else 1
        return -1 if a < b else 1
    if len(left_parts) == len(right_parts):
        return 0
    return -1 if len(left_parts) < len(right_parts) else 1


def compare_versions(left, right):
    """Semver-ish comparison; returns -1/0/1 or None for an invalid input."""
    a = parse_version(left)
    b = parse_version(right)
    if a is None or b is None:
        return None
    a_nums, a_pre = a
    b_nums, b_pre = b
    width = max(len(a_nums), len(b_nums))
    a_pad = a_nums + (0,) * (width - len(a_nums))
    b_pad = b_nums + (0,) * (width - len(b_nums))
    if a_pad != b_pad:
        return -1 if a_pad < b_pad else 1
    if a_pre is None and b_pre is None:
        return 0
    if a_pre is None:
        return 1
    if b_pre is None:
        return -1
    return _compare_identifiers(a_pre, b_pre)


# --------------------------------------------------------------------------
# Release metadata
# --------------------------------------------------------------------------

def release_version(release):
    tag = str((release or {}).get("tag_name")
              or (release or {}).get("version") or "").strip()
    if tag[:1] in ("v", "V"):
        tag = tag[1:]
    return tag


def extract_highlights(body):
    """Pull the bullet list under a "本次重点" heading out of a release note."""
    lines = (body or "").splitlines()
    collected = []
    active = False
    for line in lines:
        stripped = line.strip()
        if not active:
            if re.match(r"^#{1,3}\s*(本次重点|更新内容|更新说明)\s*$", stripped):
                active = True
            continue
        if re.match(r"^#{1,3}\s", stripped):
            break
        if stripped.startswith(("* ", "- ")):
            text = stripped[2:].strip()
            if text:
                collected.append(text)
            if len(collected) >= 8:
                break
    return collected


def summarize_release(release, version):
    body = str(release.get("body") or "")
    return {
        "version": version,
        "name": str(release.get("name") or ("v" + version)),
        "notes": body[:20000],
        "highlights": extract_highlights(body),
        "url": str(release.get("html_url") or ""),
        "published_at": str(release.get("published_at") or ""),
        "prerelease": bool(release.get("prerelease")),
    }


def asset_name_for(version, platform_name, bits):
    if platform_name.startswith("win"):
        return "pc-controller-%s-portable-win%d.zip" % (
            version, 64 if bits == 64 else 32)
    if platform_name.startswith("linux"):
        return "pc-controller-%s-linux.tar.gz" % version
    return ""


def select_asset(assets, name):
    if not name:
        return None
    for asset in assets or ():
        if not isinstance(asset, dict):
            continue
        if str(asset.get("name") or "") != name:
            continue
        url = str(asset.get("browser_download_url")
                  or asset.get("url") or "")
        if not url:
            continue
        try:
            size = int(asset.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        return {
            "name": name,
            "url": url,
            "size": size,
            "digest": str(asset.get("digest") or ""),
        }
    return None


def check_release(current_version, releases, platform_name, bits,
                  include_prerelease=None):
    """Pick the newest applicable release from a GitHub Releases listing.

    Returns ``{update_available, latest_version, release, asset}``.  When the
    newest applicable release has no asset for this platform, ``no_asset`` is
    True and ``update_available`` is False.
    """
    if include_prerelease is None:
        include_prerelease = is_prerelease(current_version)
    if not isinstance(releases, list):
        raise UpdateError("更新服务返回了无法识别的数据")
    candidates = []
    for release in releases:
        if not isinstance(release, dict) or release.get("draft"):
            continue
        version = release_version(release)
        if not version or parse_version(version) is None:
            continue
        order = compare_versions(version, current_version)
        if order is None or order <= 0:
            continue
        if (release.get("prerelease") or is_prerelease(version)) \
                and not include_prerelease:
            continue
        candidates.append((version, release))
    candidates.sort(
        key=functools.cmp_to_key(
            lambda a, b: -compare_versions(a[0], b[0])))
    if not candidates:
        return {"update_available": False, "latest_version": "",
                "release": None, "asset": None}
    version, release = candidates[0]
    summary = summarize_release(release, version)
    name = asset_name_for(version, platform_name, bits)
    asset = select_asset(release.get("assets") or [], name)
    raw_assets = []
    for item in release.get("assets") or ():
        if not isinstance(item, dict):
            continue
        raw_assets.append({
            "name": str(item.get("name") or ""),
            "url": str(item.get("browser_download_url") or ""),
            "size": int(item.get("size") or 0)
            if str(item.get("size") or "").isdigit() else 0,
            "digest": str(item.get("digest") or ""),
        })
    summary["assets"] = raw_assets
    if asset is None:
        return {"update_available": False, "latest_version": version,
                "release": summary, "asset": None, "no_asset": True}
    return {"update_available": True, "latest_version": version,
            "release": summary, "asset": asset}


# --------------------------------------------------------------------------
# Checksum resolution
# --------------------------------------------------------------------------

def sha_from_asset(asset):
    digest = str((asset or {}).get("digest") or "").strip()
    if digest.lower().startswith("sha256:"):
        digest = digest.split(":", 1)[1].strip()
    digest = digest.lower()
    return digest if _HEX64.match(digest) else ""


def sha_from_body(body, filename):
    if not filename:
        return ""
    for line in (body or "").splitlines():
        if filename not in line:
            continue
        for found in re.findall(r"[0-9a-fA-F]{64}", line):
            return found.lower()
    return ""


def parse_checksums(text):
    mapping = {}
    for line in (text or "").splitlines():
        match = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if match:
            mapping[os.path.basename(match.group(2))] = match.group(1).lower()
    return mapping


def resolve_expected_sha256(release, asset, opener=None):
    """Find the trusted SHA-256 for ``asset`` from the release metadata."""
    direct = sha_from_asset(asset)
    if direct:
        return direct
    body = str((release or {}).get("notes")
               or (release or {}).get("body") or "")
    found = sha_from_body(body, str((asset or {}).get("name") or ""))
    if found:
        return found
    for item in (release or {}).get("assets") or ():
        name = str((item or {}).get("name") or "").lower()
        if name not in ("sha256sums.txt", "sha256sums", "sha256sum"):
            continue
        url = str((item or {}).get("url") or "")
        if not url:
            continue
        try:
            raw = _fetch_text(url, opener, timeout=20)
        except UpdateError:
            continue
        found = parse_checksums(raw).get(
            str((asset or {}).get("name") or ""))
        if found:
            return found
    return ""


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def _default_opener():
    return urllib.request.build_opener()


def _url_allowed(url):
    try:
        parts = urlsplit(str(url))
    except ValueError:
        return False
    if parts.scheme == "https":
        return True
    if parts.scheme == "http":
        if os.environ.get("MIHOME_PC_UPDATE_ALLOW_HTTP") == "1":
            return True
        return (parts.hostname or "").lower() in (
            "localhost", "127.0.0.1", "::1")
    return False


def validate_update_url(url):
    if not _url_allowed(url):
        raise UpdateError("更新地址不是受信任的 HTTPS 地址，已拒绝")


def _fetch_text(url, opener=None, timeout=20, max_bytes=4 * 1024 * 1024):
    validate_update_url(url)
    opener = opener or _default_opener()
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise UpdateError("更新服务返回 HTTP %s" % exc.code)
    except Exception as exc:                    # noqa: BLE001
        raise UpdateError("无法连接更新服务（%s）" % type(exc).__name__)
    try:
        data = response.read(max_bytes + 1)
    except TypeError:                           # tiny fake responses in tests
        data = response.read()
    except Exception as exc:                    # noqa: BLE001
        raise UpdateError("读取更新信息失败（%s）" % type(exc).__name__)
    finally:
        close = getattr(response, "close", None)
        if close:
            with contextlib.suppress(Exception):
                close()
    if isinstance(data, bytes):
        if len(data) > max_bytes:
            raise UpdateError("更新信息过大")
        text = data.decode("utf-8", "replace")
    else:
        text = str(data or "")
    return text


def fetch_releases(feed_url=None, opener=None, timeout=20):
    url = feed_url or os.environ.get("MIHOME_PC_UPDATE_FEED") or DEFAULT_FEED
    text = _fetch_text(url, opener, timeout=timeout)
    try:
        payload = json.loads(text)
    except ValueError:
        raise UpdateError("更新服务返回的不是有效 JSON")
    if isinstance(payload, dict):
        if isinstance(payload.get("releases"), list):
            return payload["releases"]
        if payload.get("message"):
            raise UpdateError("更新服务返回错误：%s"
                              % str(payload.get("message"))[:160])
        raise UpdateError("更新服务返回了无法识别的数据")
    if not isinstance(payload, list):
        raise UpdateError("更新服务返回了无法识别的数据")
    return payload


def download_asset(url, dest_path, expected_sha256, expected_size=0,
                   opener=None, progress=None):
    """Download + SHA-256 verify into ``dest_path`` (atomic ``.part``)."""
    validate_update_url(url)
    expected = str(expected_sha256 or "").strip().lower()
    if not _HEX64.match(expected):
        raise UpdateError("发布说明缺少 SHA-256 校验值，已拒绝自动安装")
    opener = opener or _default_opener()
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    part = dest_path + ".part"
    directory = os.path.dirname(os.path.abspath(dest_path))
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    sha = hashlib.sha256()
    done = 0
    try:
        try:
            response = opener.open(request, timeout=60)
        except urllib.error.HTTPError as exc:
            raise UpdateError("下载更新包失败（HTTP %s）" % exc.code)
        except Exception as exc:                # noqa: BLE001
            raise UpdateError("下载更新包失败（%s）" % type(exc).__name__)
        try:
            status = getattr(response, "status", 200)
            if status is not None and int(status) != 200:
                raise UpdateError("下载更新包失败（HTTP %s）" % status)
            total = 0
            headers = getattr(response, "headers", None)
            if headers is not None:
                with contextlib.suppress(Exception):
                    total = int(headers.get("Content-Length") or 0)
            if not total:
                total = int(expected_size or 0)
            with open(part, "wb") as handle:
                while True:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    done += len(chunk)
                    if done > MAX_DOWNLOAD_BYTES:
                        raise UpdateError("更新包过大，已拒绝安装")
                    sha.update(chunk)
                    handle.write(chunk)
                    if progress:
                        with contextlib.suppress(Exception):
                            progress(done, total)
        finally:
            close = getattr(response, "close", None)
            if close:
                with contextlib.suppress(Exception):
                    close()
        actual = sha.hexdigest()
        if actual.lower() != expected:
            raise UpdateError("更新包校验失败（SHA-256 不匹配），已取消安装")
        os.replace(part, dest_path)
        return actual
    except UpdateError:
        _remove_quiet(part)
        raise
    except Exception as exc:                    # noqa: BLE001
        _remove_quiet(part)
        raise UpdateError("下载更新包失败（%s）" % type(exc).__name__)


# --------------------------------------------------------------------------
# Safe extraction
# --------------------------------------------------------------------------

def _remove_quiet(path):
    with contextlib.suppress(OSError):
        if os.path.isdir(path):
            shutil.rmtree(path)
        elif os.path.exists(path):
            os.remove(path)


def _safe_parts(name):
    text = str(name or "").replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if not text or text.startswith("/") or "\x00" in text:
        raise UpdateError("更新包包含非法路径")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise UpdateError("更新包包含非法路径")
    if ":" in parts[0]:
        raise UpdateError("更新包包含非法路径")
    return parts


def read_package_version(root):
    path = os.path.join(root, "mihome_pc", "__init__.py")
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError:
        return ""
    match = re.search(r'^VERSION\s*=\s*["\']([^"\']+)["\']', text, re.M)
    return match.group(1) if match else ""


def _check_extracted_version(root, target_version):
    found = read_package_version(root)
    if not found:
        raise UpdateError("更新包内容不完整（缺少 mihome_pc 包）")
    if found != target_version:
        raise UpdateError("更新包版本与发布版本不一致")
    return found


def extract_windows_zip(archive_path, dest_root, target_version):
    """Extract the Windows distribution zip (top folder ``mihome-pc/``).

    Path traversal, symlinks and zip bombs are rejected; the result must look
    like a complete distribution with the expected version.
    """
    if not os.path.isdir(dest_root):
        os.makedirs(dest_root)
    total = 0
    with zipfile.ZipFile(archive_path) as archive:
        entries = []
        tops = set()
        for info in archive.infolist():
            parts = _safe_parts(info.filename)
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise UpdateError("更新包包含符号链接，已拒绝")
            if info.is_dir():
                continue
            total += max(0, int(info.file_size or 0))
            if total > MAX_EXTRACTED_BYTES:
                raise UpdateError("更新包解压后过大，已拒绝")
            tops.add(parts[0])
            entries.append((info, parts))
        if len(tops) != 1:
            raise UpdateError("更新包结构无法识别")
        for info, parts in entries:
            if len(parts) < 2:
                continue
            target = os.path.join(dest_root, *parts[1:])
            parent = os.path.dirname(target)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
            with archive.open(info, "r") as source, open(target, "wb") as sink:
                shutil.copyfileobj(source, sink, 1024 * 1024)
        if not os.path.isfile(os.path.join(dest_root, "python38",
                                           "pythonw.exe")):
            raise UpdateError("更新包内容不完整（缺少 Windows 运行环境）")
    _check_extracted_version(dest_root, target_version)
    return dest_root


def extract_linux_tar(archive_path, dest_root, target_version):
    """Extract only ``lib/mihome_pc/**`` from the Linux tarball into dest."""
    if not os.path.isdir(dest_root):
        os.makedirs(dest_root)
    total = 0
    count = 0
    with tarfile.open(archive_path, "r:gz") as archive:
        for member in archive.getmembers():
            parts = _safe_parts(member.name)
            if member.issym() or member.islnk() or member.ischr() \
                    or member.isblk() or member.isfifo():
                raise UpdateError("更新包包含不支持的条目，已拒绝")
            if len(parts) >= 3 and parts[0] == "lib" \
                    and parts[1] == "mihome_pc":
                if member.isdir():
                    continue
                if not member.isfile():
                    raise UpdateError("更新包包含不支持的条目，已拒绝")
                total += max(0, int(member.size or 0))
                if total > MAX_EXTRACTED_BYTES:
                    raise UpdateError("更新包解压后过大，已拒绝")
                sub = parts[2:]
                target = os.path.join(dest_root, "mihome_pc", *sub)
                parent = os.path.dirname(target)
                if parent and not os.path.isdir(parent):
                    os.makedirs(parent)
                source = archive.extractfile(member)
                if source is None:
                    raise UpdateError("更新包条目无法读取")
                with source, open(target, "wb") as sink:
                    shutil.copyfileobj(source, sink, 1024 * 1024)
                count += 1
    if not count:
        raise UpdateError("更新包内容不完整（缺少 mihome_pc 包）")
    _check_extracted_version(dest_root, target_version)
    return dest_root


# --------------------------------------------------------------------------
# Installation detection
# --------------------------------------------------------------------------

def detect_install(root, platform_name=None):
    """Return ``(kind, reason)``; kind is ``"win"``/``"linux"`` or ``""``."""
    platform_name = platform_name or sys.platform
    if platform_name.startswith("win"):
        py = os.path.join(root, "python38", "pythonw.exe")
        if os.path.isfile(py) and os.path.isfile(os.path.join(root, "_boot.pyw")):
            parent = os.path.dirname(root) or root
            if not os.access(parent, os.W_OK):
                return "", "程序所在目录没有写入权限，无法自动更新"
            return "win", ""
        return "", "源码运行模式不支持客户端内自动更新，请更新源码后重新启动"
    if platform_name.startswith("linux"):
        if os.path.isfile(os.path.join(root, "CHANGELOG.md")) \
                and os.path.isdir(os.path.join(root, "tests")):
            return "", "源码运行模式不支持客户端内自动更新，请更新源码后重新启动"
        if not os.path.isfile(os.path.join(root, "mihome_pc", "__init__.py")):
            return "", "无法识别当前安装目录，不支持自动更新"
        if not os.access(root, os.W_OK):
            return "", "当前安装目录没有写入权限（系统包管理器安装），请用系统更新方式升级"
        parent = os.path.dirname(root) or root
        if not os.access(parent, os.W_OK):
            return "", "程序所在目录没有写入权限，无法自动更新"
        return "linux", ""
    return "", "当前系统不支持客户端内自动更新"


# --------------------------------------------------------------------------
# Helper scripts (ASCII only on purpose)
# --------------------------------------------------------------------------

WINDOWS_HELPER = r"""param(
  [int]$AppPid,
  [string]$Root,
  [string]$Staging,
  [string]$Backup,
  [string]$StateFile,
  [string]$NewVersion,
  [string]$OldVersion,
  [string]$Mode,
  [string]$Port,
  [string]$LogFile
)
$ErrorActionPreference = 'Stop'
function Write-Log([string]$text) {
  try {
    $line = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $text
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
  } catch { }
}
function Write-State([string]$phase, [string]$code) {
  try {
    $dir = Split-Path -Parent $StateFile
    if ($dir -and -not (Test-Path $dir)) {
      New-Item -ItemType Directory -Force -Path $dir | Out-Null
    }
    $lines = @('phase=' + $phase, 'from=' + $OldVersion, 'to=' + $NewVersion)
    if ($code) { $lines += ('code=' + $code) }
    Set-Content -Path $StateFile -Value $lines -Encoding ASCII
  } catch { Write-Log ('state write failed: ' + $_.Exception.Message) }
}
function Start-Client([string]$targetRoot) {
  $py = Join-Path $targetRoot 'python38\pythonw.exe'
  $clientArgs = @('-m', 'mihome_pc', $Mode, '--port', $Port, '--no-browser')
  Start-Process -FilePath $py -ArgumentList $clientArgs -WorkingDirectory $targetRoot -WindowStyle Hidden | Out-Null
}
function Wait-ForExit {
  for ($i = 0; $i -lt 200; $i++) {
    $p = Get-Process -Id $AppPid -ErrorAction SilentlyContinue
    if (-not $p) { return $true }
    Start-Sleep -Milliseconds 200
  }
  try { Stop-Process -Id $AppPid -Force -ErrorAction SilentlyContinue } catch { }
  Start-Sleep -Milliseconds 800
  $p = Get-Process -Id $AppPid -ErrorAction SilentlyContinue
  return (-not $p)
}
function Move-WithRetry([string]$from, [string]$to) {
  for ($i = 0; $i -lt 40; $i++) {
    try {
      Rename-Item -Path $from -NewName (Split-Path -Leaf $to) -ErrorAction Stop
      return
    } catch {
      if ($i -eq 39) { throw }
      Start-Sleep -Milliseconds 250
    }
  }
}
Write-Log ('helper start pid=' + $AppPid)
if (-not (Wait-ForExit)) { Write-State 'error' 'app_still_running'; exit 1 }
Start-Sleep -Milliseconds 400
$oldData = Join-Path $Root 'data'
if (Test-Path $oldData) {
  $newData = Join-Path $Staging 'data'
  if (-not (Test-Path $newData)) {
    Copy-Item -Path $oldData -Destination $newData -Recurse -Force
  }
}
$oldLogs = Join-Path $Root 'logs'
if (Test-Path $oldLogs) {
  $newLogs = Join-Path $Staging 'logs'
  if (-not (Test-Path $newLogs)) {
    Copy-Item -Path $oldLogs -Destination $newLogs -Recurse -Force
  }
}
$wasPortable = Test-Path (Join-Path $Root 'portable.flag')
if (-not $wasPortable) {
  $flag = Join-Path $Staging 'portable.flag'
  if (Test-Path $flag) { Remove-Item -Path $flag -Force }
}
$swapped = $false
try {
  Move-WithRetry $Root $Backup
  try {
    Move-WithRetry $Staging $Root
    $swapped = $true
  } catch {
    Write-Log ('staging rename failed: ' + $_.Exception.Message)
    if ((Test-Path $Backup) -and (-not (Test-Path $Root))) {
      try { Move-WithRetry $Backup $Root } catch { Write-Log ('restore failed: ' + $_.Exception.Message) }
    }
    throw
  }
} catch {
  $swapped = $false
}
if (-not $swapped) {
  Write-State 'error' 'swap_failed'
  Write-Log 'swap failed'
  try {
    if (Test-Path (Join-Path $Root 'python38\pythonw.exe')) { Start-Client $Root }
  } catch { }
  exit 1
}
try {
  $newPy = Join-Path $Root 'python38\pythonw.exe'
  $proc = Start-Process -FilePath $newPy -ArgumentList @('-m', 'mihome_pc', $Mode, '--port', $Port, '--no-browser') -WorkingDirectory $Root -WindowStyle Hidden -PassThru
  Start-Sleep -Seconds 2
  if ($proc.HasExited) { throw 'new process exited' }
  Write-State 'done' ''
  Write-Log ('update done -> ' + $NewVersion)
  try {
    if (Test-Path $Backup) { Remove-Item -Path $Backup -Recurse -Force -ErrorAction SilentlyContinue }
  } catch { }
  exit 0
} catch {
  Write-Log ('new version failed to start: ' + $_.Exception.Message)
  $failedRoot = $Root + '.failed-' + $PID
  try {
    if (Test-Path $Root) { Move-WithRetry $Root $failedRoot }
    if (Test-Path $Backup) { Move-WithRetry $Backup $Root }
    if (Test-Path (Join-Path $Root 'python38\pythonw.exe')) { Start-Client $Root }
    Write-State 'error' 'new_start_failed'
  } catch {
    Write-Log ('rollback failed: ' + $_.Exception.Message)
    Write-State 'error' 'rollback_failed'
  }
  exit 1
}
"""

POSIX_HELPER = r"""#!/bin/sh
APP_PID="$1"
ROOT="$2"
STAGING="$3"
BACKUP="$4"
STATE_FILE="$5"
PYTHON="$6"
PORT="$7"
NEW_VERSION="$8"
OLD_VERSION="$9"
MODE="${10}"
LOG_FILE="${11}"
log() {
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null || echo now)" "$1" >> "$LOG_FILE" 2>/dev/null || true
}
write_state() {
  phase="$1"
  code="$2"
  dir=$(dirname "$STATE_FILE")
  mkdir -p "$dir" 2>/dev/null || true
  tmp="$STATE_FILE.tmp.$$"
  {
    printf 'phase=%s\nfrom=%s\nto=%s\n' "$phase" "$OLD_VERSION" "$NEW_VERSION"
    if [ -n "$code" ]; then printf 'code=%s\n' "$code"; fi
  } > "$tmp" 2>/dev/null && mv "$tmp" "$STATE_FILE" 2>/dev/null || true
}
start_client() {
  target_root="$1"
  (
    cd "$target_root" || exit 1
    if [ -n "$(command -v nohup 2>/dev/null)" ]; then
      PYTHONPATH="$target_root${PYTHONPATH:+:$PYTHONPATH}" nohup "$PYTHON" -m mihome_pc "$MODE" --port "$PORT" --no-browser >> "$LOG_FILE" 2>&1 &
    else
      PYTHONPATH="$target_root${PYTHONPATH:+:$PYTHONPATH}" "$PYTHON" -m mihome_pc "$MODE" --port "$PORT" --no-browser >> "$LOG_FILE" 2>&1 &
    fi
    echo $! > "$LOG_FILE.newpid" 2>/dev/null || true
  )
}
log "helper start pid=$APP_PID"
i=0
while [ "$i" -lt 150 ]; do
  if ! kill -0 "$APP_PID" 2>/dev/null; then break; fi
  sleep 0.2 2>/dev/null || sleep 1
  i=$((i+1))
done
if kill -0 "$APP_PID" 2>/dev/null; then
  kill -TERM "$APP_PID" 2>/dev/null || true
  sleep 1
  if kill -0 "$APP_PID" 2>/dev/null; then kill -KILL "$APP_PID" 2>/dev/null || true; fi
  sleep 1
fi
if kill -0 "$APP_PID" 2>/dev/null; then write_state error app_still_running; exit 1; fi
sleep 1
if [ -d "$ROOT/data" ] && [ ! -d "$STAGING/data" ]; then cp -R "$ROOT/data" "$STAGING/data" 2>/dev/null || true; fi
if [ -d "$ROOT/logs" ] && [ ! -d "$STAGING/logs" ]; then cp -R "$ROOT/logs" "$STAGING/logs" 2>/dev/null || true; fi
if [ ! -f "$ROOT/portable.flag" ]; then rm -f "$STAGING/portable.flag" 2>/dev/null || true; fi
if ! mv "$ROOT" "$BACKUP"; then
  log "rename old failed"
  write_state error swap_failed
  exit 1
fi
if ! mv "$STAGING" "$ROOT"; then
  log "rename new failed"
  mv "$BACKUP" "$ROOT" 2>/dev/null || true
  write_state error swap_failed
  if [ -f "$ROOT/mihome_pc/__init__.py" ]; then start_client "$ROOT"; fi
  exit 1
fi
start_client "$ROOT"
sleep 2
newpid="$(cat "$LOG_FILE.newpid" 2>/dev/null || true)"
if [ -n "$newpid" ] && kill -0 "$newpid" 2>/dev/null; then
  write_state done ""
  log "update done -> $NEW_VERSION"
  rm -rf "$BACKUP" 2>/dev/null || true
  exit 0
fi
log "new version failed to start"
failed="$ROOT.failed.$$"
if mv "$ROOT" "$failed" 2>/dev/null && mv "$BACKUP" "$ROOT" 2>/dev/null; then
  start_client "$ROOT"
  write_state error new_start_failed
else
  write_state error rollback_failed
fi
exit 1
"""


HELPER_ERRORS = {
    "swap_failed": "更新安装时替换程序目录失败，已恢复原版本；请确认程序目录可写后重试。",
    "new_start_failed": "新版本启动失败，已自动回退到原版本。",
    "rollback_failed": "更新失败且自动回退未完成，请重新下载安装包覆盖安装。",
    "app_still_running": "旧程序未能按时退出，更新已取消。",
    "spawn_failed": "无法启动更新辅助程序，更新已取消。",
}


# --------------------------------------------------------------------------
# State file helpers
# --------------------------------------------------------------------------

def _write_state_file(path, phase, from_version="", to_version="",
                      port="", code=""):
    directory = os.path.dirname(os.path.abspath(path))
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    lines = ["phase=%s" % phase]
    if from_version:
        lines.append("from=%s" % from_version)
    if to_version:
        lines.append("to=%s" % to_version)
    if port:
        lines.append("port=%s" % port)
    if code:
        lines.append("code=%s" % code)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="ascii", errors="replace", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
        handle.flush()
        with contextlib.suppress(OSError):
            os.fsync(handle.fileno())
    os.replace(tmp, path)


def _read_state_file(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return {}
    data = {}
    for line in lines:
        key, sep, value = line.partition("=")
        if sep:
            data[key.strip()] = value.strip()
    return data


def _atomic_json(path, payload):
    directory = os.path.dirname(os.path.abspath(path))
    if directory and not os.path.isdir(directory):
        os.makedirs(directory)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.remove(tmp)


def _log(message):
    try:
        from . import logs
        logs.get("update").info(message)
    except Exception:                           # noqa: BLE001
        pass


# --------------------------------------------------------------------------
# Update manager
# --------------------------------------------------------------------------

class UpdateManager:
    """State machine shared by the HTTP plugin and the update tests."""

    RUNNING = ("downloading", "verifying", "extracting", "staging",
               "restarting")

    def __init__(self, data_dir, root=None, current_version=None, port=0,
                 mode="app", platform_name=None, bits=None, python_exe=None,
                 feed_url=None, opener=None, spawn_helper=None, exit_fn=None,
                 temp_base=None, install_kind=None, unsupported_reason=None):
        from . import VERSION
        self.data_dir = data_dir
        self.root = os.path.abspath(
            root or os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self.current_version = current_version or VERSION
        self.port = int(port or 0)
        self.mode = mode or "app"
        self.platform_name = platform_name or sys.platform
        self.bits = int(bits or (64 if sys.maxsize > 2 ** 32 else 32))
        self.python_exe = python_exe or sys.executable
        self.feed_url = (feed_url or os.environ.get("MIHOME_PC_UPDATE_FEED")
                         or DEFAULT_FEED)
        self.opener = opener or _default_opener()
        self._spawn_override = spawn_helper
        self._exit_fn = exit_fn or (lambda: os._exit(0))
        self.temp_base = temp_base
        self._lock = threading.RLock()
        self._update_dir = os.path.join(data_dir, "updates")
        self._state_file = os.path.join(self._update_dir, "state.txt")
        self._cache_file = os.path.join(self._update_dir, "check.json")
        self._state = "idle"
        self._message = ""
        self._error = ""
        self._progress = 0
        self._checked_at = 0
        self._cache_version = ""
        self._has_update = False
        self._latest = None
        self._asset = None
        self._release_raw = None
        self._just_updated = None
        self._busy = False
        if install_kind is not None:
            self.install_kind = install_kind
            self.reason = "" if install_kind else (
                unsupported_reason or "当前环境不支持自动更新")
            self.supported = bool(install_kind)
        else:
            self.install_kind, self.reason = detect_install(
                self.root, self.platform_name)
            self.supported = bool(self.install_kind)
            if not self.supported and unsupported_reason:
                self.reason = unsupported_reason
        self._load_cache()
        self._load_result()

    # -- persistence ---------------------------------------------------
    def _load_cache(self):
        try:
            with open(self._cache_file, encoding="utf-8") as handle:
                cache = json.load(handle)
        except (OSError, ValueError):
            return
        if not isinstance(cache, dict):
            return
        if cache.get("current_version") != self.current_version:
            return
        try:
            self._checked_at = float(cache.get("checked_at") or 0)
        except (TypeError, ValueError):
            self._checked_at = 0
        self._cache_version = self.current_version
        self._latest = cache.get("latest") if isinstance(
            cache.get("latest"), dict) else None
        self._asset = cache.get("asset") if isinstance(
            cache.get("asset"), dict) else None
        self._release_raw = cache.get("release") if isinstance(
            cache.get("release"), dict) else None
        order = compare_versions(
            (self._latest or {}).get("version") or "", self.current_version)
        self._has_update = bool(self._asset and order is not None and order > 0)
        if self._has_update:
            self._state = "available"
            self._message = "发现新版本 v%s" % self._latest.get("version")
        elif self._latest:
            self._state = "up_to_date"
            self._message = "已是最新版本"

    def _save_cache(self):
        with self._lock:
            payload = {
                "checked_at": self._checked_at,
                "current_version": self._cache_version,
                "latest": self._latest,
                "asset": self._asset,
                "release": self._release_raw,
            }
        with contextlib.suppress(OSError, ValueError):
            _atomic_json(self._cache_file, payload)

    def _load_result(self):
        state = _read_state_file(self._state_file)
        if not state:
            return
        phase = state.get("phase") or ""
        from_version = state.get("from") or ""
        to_version = state.get("to") or ""
        if phase == "done":
            try:
                at = int(os.path.getmtime(self._state_file))
            except OSError:
                at = int(time.time())
            self._just_updated = {"from": from_version, "to": to_version,
                                  "at": at}
            self._state = "idle"
            self._message = ""
        elif phase == "restarting":
            if to_version and to_version == self.current_version:
                self._just_updated = {"from": from_version, "to": to_version,
                                      "at": int(time.time())}
            else:
                self._error = "上次更新未完成（当前仍在 v%s）" % self.current_version
                self._state = "error"
                self._message = self._error
        elif phase == "error":
            code = state.get("code") or ""
            self._error = HELPER_ERRORS.get(
                code, "更新失败（%s），请重试或手动安装。" % (code or "未知原因"))
            self._state = "error"
            self._message = self._error

    # -- snapshots -----------------------------------------------------
    def snapshot(self):
        with self._lock:
            return {
                "current_version": self.current_version,
                "supported": self.supported,
                "reason": "" if self.supported else self.reason,
                "install_kind": self.install_kind,
                "state": self._state,
                "message": self._message,
                "progress": self._progress,
                "has_update": self._has_update,
                "latest": self._latest,
                "checked_at": self._checked_at,
                "just_updated": self._just_updated,
                "error": self._error,
                "can_install": bool(
                    self.supported and self._has_update and self._asset
                    and not self._busy),
                "busy": self._busy,
            }

    def _set(self, state=None, message=None, progress=None, error=None,
             busy=None):
        with self._lock:
            if state is not None:
                self._state = state
            if message is not None:
                self._message = message
            if progress is not None:
                self._progress = max(0, min(100, int(progress)))
            if error is not None:
                self._error = error
            if busy is not None:
                self._busy = bool(busy)
            return self.snapshot()

    # -- check ---------------------------------------------------------
    def check(self, force=False):
        with self._lock:
            if not self.supported:
                self._message = self.reason
                return self.snapshot()
            if self._busy:
                return self.snapshot()
            fresh = (self._checked_at
                     and (time.time() - self._checked_at) < CHECK_TTL
                     and self._cache_version == self.current_version)
            if not force and fresh:
                return self.snapshot()
            self._state = "checking"
            self._message = "正在检查更新…"
            self._error = ""
        try:
            releases = fetch_releases(self.feed_url, self.opener)
            result = check_release(
                self.current_version, releases, self.platform_name, self.bits)
        except UpdateError as exc:
            self._set(state="error", error=str(exc),
                      message="检查更新失败：%s" % exc)
            return self.snapshot()
        with self._lock:
            self._checked_at = time.time()
            self._cache_version = self.current_version
            self._latest = None
            self._release_raw = None
            self._asset = None
            self._has_update = False
            if result.get("release"):
                raw = dict(result["release"])
                self._latest = {
                    "version": raw.get("version"),
                    "name": raw.get("name"),
                    "highlights": raw.get("highlights") or [],
                    "notes": raw.get("notes") or "",
                    "url": raw.get("url") or "",
                    "published_at": raw.get("published_at") or "",
                    "prerelease": bool(raw.get("prerelease")),
                }
                self._release_raw = raw
            self._asset = result.get("asset")
            self._has_update = bool(result.get("update_available"))
            self._error = ""
            if self._has_update:
                self._state = "available"
                self._message = "发现新版本 v%s" % result.get("latest_version")
            elif result.get("no_asset"):
                self._state = "up_to_date"
                self._message = ("最新版本 v%s 没有适用于当前系统的安装包"
                                 % result.get("latest_version"))
            else:
                self._state = "up_to_date"
                self._message = "已是最新版本"
        self._save_cache()
        _log("update check: current=%s has_update=%s latest=%s"
             % (self.current_version, self._has_update,
                (self._latest or {}).get("version") or "-"))
        return self.snapshot()

    # -- install -------------------------------------------------------
    def start_install(self):
        with self._lock:
            if not self.supported:
                raise UpdateError(self.reason)
            if self._busy or self._state in self.RUNNING:
                return self.snapshot()
            if not self._has_update or not self._asset:
                raise UpdateError("当前没有可安装的更新，请先检查更新")
            if self.port <= 0:
                raise UpdateError("未获取到服务端口，无法自动重启程序")
            self._busy = True
            self._state = "downloading"
            self._progress = 2
            self._message = "准备下载更新…"
            self._error = ""
            worker = threading.Thread(
                target=self._install_worker, name="update-install")
            worker.daemon = True
            worker.start()
            return self.snapshot()

    def _install_worker(self):
        staging = self.root + ".new-" + str(os.getpid())
        version = (self._latest or {}).get("version") or ""
        try:
            asset = dict(self._asset or {})
            release = dict(self._release_raw or {})
            if not asset.get("url") or not version:
                raise UpdateError("更新信息不完整，请重新检查更新")
            sha = resolve_expected_sha256(release, asset, self.opener)
            if not sha:
                raise UpdateError(
                    "发布说明缺少 SHA-256 校验值，已拒绝自动安装")
            filename = re.sub(
                r"[^0-9A-Za-z._-]", "_",
                str(asset.get("name") or "update.bin"))
            archive_path = os.path.join(
                self._update_dir, "%s-%s" % (version, filename))
            self._set(state="downloading",
                      message="正在下载 v%s…" % version, progress=4,
                      error="")
            self._log_to("downloading %s" % asset.get("url"))

            def progress(done, total):
                if total:
                    percent = 4 + int(56 * done / float(total))
                else:
                    percent = min(60, 10 + done // (512 * 1024))
                with self._lock:
                    self._progress = max(4, min(60, percent))
                    self._message = "正在下载更新包… %d%%" % self._progress

            download_asset(asset["url"], archive_path, sha,
                           asset.get("size") or 0, self.opener, progress)
            self._set(state="verifying", message="正在校验更新包…",
                      progress=64)
            if os.path.isdir(staging):
                shutil.rmtree(staging, ignore_errors=True)
            os.makedirs(staging)
            self._set(state="extracting", message="正在解压更新包…",
                      progress=70)
            if self.install_kind == "win":
                extract_windows_zip(archive_path, staging, version)
            else:
                extract_linux_tar(archive_path, staging, version)
            self._set(state="staging", message="正在准备新版本…", progress=88)
            backup = self.root + ".old-" + str(os.getpid())
            _remove_quiet(backup)
            _write_state_file(
                self._state_file, "restarting",
                from_version=self.current_version, to_version=version,
                port=str(self.port))
            self._set(state="restarting",
                      message="更新已就绪，程序即将自动重启…", progress=100)
            spawn = self._spawn_override or self._spawn_default
            spawn(staging, backup, version)
            _log("update staged %s -> %s, restart scheduled"
                 % (self.current_version, version))
            timer = threading.Timer(1.0, self._exit_fn)
            timer.daemon = True
            timer.start()
        except Exception as exc:                # noqa: BLE001
            _remove_quiet(staging)
            # Still running in this process: a stale "restarting" marker
            # would otherwise look like an interrupted update on next launch.
            with contextlib.suppress(OSError):
                os.remove(self._state_file)
            message = str(exc) if isinstance(exc, UpdateError) \
                else "更新失败（%s）" % type(exc).__name__
            self._set(state="error", message=message, error=message,
                      progress=0, busy=False)
            _log("update failed: %s" % message)

    def _log_to(self, message):
        _log(message)

    def _spawn_default(self, staging, backup, version):
        helper_dir = tempfile.mkdtemp(
            prefix="pc-controller-update-", dir=self.temp_base or None)
        log_path = os.path.join(helper_dir, "update.log")
        if self.install_kind == "win":
            script_path = os.path.join(helper_dir, "apply_update.ps1")
            with open(script_path, "w", encoding="ascii", newline="\r\n") as handle:
                handle.write(WINDOWS_HELPER)
            powershell = (shutil.which("powershell.exe")
                          or shutil.which("powershell")
                          or os.path.join(
                              os.environ.get("SYSTEMROOT", r"C:\Windows"),
                              "System32", "WindowsPowerShell", "v1.0",
                              "powershell.exe"))
            if not os.path.isfile(powershell):
                raise UpdateError("找不到 PowerShell，无法自动更新")
            flags = 0
            if os.name == "nt":
                flags = (getattr(subprocess, "DETACHED_PROCESS", 0x8)
                         | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
                         | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            command = [
                powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-WindowStyle", "Hidden", "-File", script_path,
                "-AppPid", str(os.getpid()), "-Root", self.root,
                "-Staging", staging, "-Backup", backup,
                "-StateFile", self._state_file,
                "-NewVersion", version, "-OldVersion", self.current_version,
                "-Mode", self.mode, "-Port", str(self.port),
                "-LogFile", log_path,
            ]
            try:
                subprocess.Popen(
                    command, cwd=helper_dir, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=flags, close_fds=True)
            except OSError as exc:
                raise UpdateError("无法启动更新辅助程序（%s）"
                                  % type(exc).__name__)
            return
        script_path = os.path.join(helper_dir, "apply_update.sh")
        with open(script_path, "w", encoding="ascii", newline="\n") as handle:
            handle.write(POSIX_HELPER)
        with contextlib.suppress(OSError):
            os.chmod(script_path, 0o700)
        command = [
            "/bin/sh", script_path, str(os.getpid()), self.root, staging,
            backup, self._state_file, self.python_exe, str(self.port),
            version, self.current_version, self.mode, log_path,
        ]
        try:
            subprocess.Popen(
                command, cwd=helper_dir, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, close_fds=True)
        except OSError as exc:
            raise UpdateError("无法启动更新辅助程序（%s）"
                              % type(exc).__name__)

    # -- acknowledgement ----------------------------------------------
    def acknowledge(self):
        with self._lock:
            self._just_updated = None
            state = _read_state_file(self._state_file)
            if state.get("phase") in ("done", "error", "restarting"):
                with contextlib.suppress(OSError):
                    os.remove(self._state_file)
            if self._state == "error" and not self._has_update:
                self._state = "idle"
                self._error = ""
                self._message = ""
            return self.snapshot()
