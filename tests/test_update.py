"""Self-update tests: versions, release selection, checksums, extraction, flow."""
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc import update  # noqa: E402


class FakeResponse:
    def __init__(self, data):
        self.data = data
        self.status = 200
        self.headers = {}

    def read(self, size=-1):
        if size is None or size < 0:
            out, self.data = self.data, b""
            return out
        out, self.data = self.data[:size], self.data[size:]
        return out

    def close(self):
        return None


class FakeOpener:
    def __init__(self, routes):
        self.routes = routes

    def open(self, request, timeout=None):
        url = getattr(request, "full_url", request)
        if url not in self.routes:
            raise OSError("no route for %s" % url)
        payload = self.routes[url]
        if isinstance(payload, Exception):
            raise payload
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        return FakeResponse(payload)


def make_windows_zip(version, extra=None, omit_python=False):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mihome-pc/mihome_pc/__init__.py",
                         'VERSION = "%s"\n' % version)
        archive.writestr("mihome-pc/mihome_pc/update.py", "# stub\n")
        if not omit_python:
            archive.writestr("mihome-pc/python38/pythonw.exe", b"MZ")
        archive.writestr("mihome-pc/_boot.pyw", b"print('boot')\n")
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return buffer.getvalue()


def make_linux_tar(version, extra_members=None):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in (("lib/mihome_pc/__init__.py",
                            ('VERSION = "%s"\n' % version).encode()),
                           ("lib/mihome_pc/update.py", b"# stub\n"),
                           ("install.sh", b"#!/bin/sh\n")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for info, data in (extra_members or []):
            archive.addfile(info, io.BytesIO(data) if data is not None else None)
    return buffer.getvalue()


def release_for(version, asset_name, asset_bytes, body_sha=True, digest=""):
    digest_value = ("sha256:%s" % digest) if digest else ""
    body = "# PC 控制端 %s 发布说明\n\n## 本次重点\n\n* 修复了示例问题\n* 增加了示例功能\n" % version
    if body_sha:
        body += "\n| `%s` | 1 MB | `%s` |\n" % (
            asset_name, hashlib.sha256(asset_bytes).hexdigest())
    return {
        "tag_name": "v" + version,
        "name": "PC 控制端 v" + version,
        "body": body,
        "draft": False,
        "prerelease": "-rc" in version,
        "html_url": "https://example.test/releases/v" + version,
        "published_at": "2026-12-31T00:00:00Z",
        "assets": [{
            "name": asset_name,
            "browser_download_url": "https://example.test/download/" + asset_name,
            "size": len(asset_bytes),
            "digest": digest_value,
        }],
    }


class VersionTests(unittest.TestCase):
    def test_ordering(self):
        ordered = ["0.7.9", "0.8.0-rc.1", "0.8.0-rc.2", "0.8.0-rc.10",
                   "0.8.0", "0.8.1"]
        for left, right in zip(ordered, ordered[1:]):
            self.assertEqual(update.compare_versions(left, right), -1,
                             (left, right))
            self.assertEqual(update.compare_versions(right, left), 1)
        self.assertEqual(update.compare_versions("v0.8.0-rc.2", "0.8.0-rc.2"), 0)
        self.assertEqual(update.compare_versions("bad", "0.8.0"), None)
        self.assertEqual(update.compare_versions("0.8", "0.8.0"), 0)

    def test_prerelease_detection(self):
        self.assertTrue(update.is_prerelease("0.8.0-rc.2"))
        self.assertFalse(update.is_prerelease("0.8.0"))


class ReleaseSelectionTests(unittest.TestCase):
    def test_ignores_draft_and_older(self):
        releases = [
            {"tag_name": "v0.8.1", "draft": True, "prerelease": False,
             "assets": []},
            {"tag_name": "v0.8.0-rc.1", "draft": False, "prerelease": True,
             "assets": []},
            {"tag_name": "v0.8.0-rc.2", "draft": False, "prerelease": True,
             "assets": []},
        ]
        result = update.check_release(
            "0.8.0-rc.2", releases, "win32", 64)
        self.assertFalse(result["update_available"])
        self.assertIsNone(result["release"])

    def test_picks_highest_stable_and_asset(self):
        asset_bytes = make_windows_zip("0.8.0")
        name = "pc-controller-0.8.0-portable-win64.zip"
        releases = [
            release_for("0.8.0-rc.3", "pc-controller-0.8.0-rc.3-portable-win64.zip",
                        make_windows_zip("0.8.0-rc.3")),
            release_for("0.8.0", name, asset_bytes),
        ]
        result = update.check_release("0.8.0-rc.2", releases, "win32", 64)
        self.assertTrue(result["update_available"])
        self.assertEqual(result["latest_version"], "0.8.0")
        self.assertEqual(result["asset"]["name"], name)
        self.assertEqual(result["release"]["highlights"],
                         ["修复了示例问题", "增加了示例功能"])

    def test_stable_current_ignores_newer_prerelease(self):
        releases = [
            release_for("0.9.0-rc.1", "pc-controller-0.9.0-rc.1-linux.tar.gz",
                        make_linux_tar("0.9.0-rc.1")),
            release_for("0.8.1", "pc-controller-0.8.1-linux.tar.gz",
                        make_linux_tar("0.8.1")),
        ]
        result = update.check_release("0.8.0", releases, "linux", 64)
        self.assertEqual(result["latest_version"], "0.8.1")
        asset = update.select_asset(
            releases[1]["assets"], "pc-controller-0.8.1-linux.tar.gz")
        self.assertEqual(asset["name"], "pc-controller-0.8.1-linux.tar.gz")

    def test_missing_asset_for_platform(self):
        releases = [release_for(
            "0.8.1", "pc-controller-0.8.1-portable-win64.zip",
            make_windows_zip("0.8.1"))]
        result = update.check_release("0.8.0-rc.2", releases, "linux", 64)
        self.assertTrue(result.get("no_asset"))
        self.assertFalse(result["update_available"])
        self.assertEqual(result["latest_version"], "0.8.1")


class ChecksumTests(unittest.TestCase):
    def test_sources(self):
        data = b"payload"
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(update.sha_from_asset({"digest": "sha256:" + digest}),
                         digest)
        self.assertEqual(update.sha_from_asset({"digest": digest}), digest)
        self.assertEqual(update.sha_from_asset({"digest": "md5:abc"}), "")
        body = "| `pkg.zip` | 1 MB | `%s` |" % digest
        self.assertEqual(update.sha_from_body(body, "pkg.zip"), digest)
        self.assertEqual(update.sha_from_body(body, "other.zip"), "")
        sums = "%s  pkg.zip\n%s *other.zip\n" % (digest, "b" * 64)
        parsed = update.parse_checksums(sums)
        self.assertEqual(parsed["pkg.zip"], digest)
        self.assertEqual(parsed["other.zip"], "b" * 64)

    def test_resolve_prefers_asset_digest_and_sums_asset(self):
        data = b"payload"
        digest = hashlib.sha256(data).hexdigest()
        asset = {"name": "pkg.zip", "url": "https://example.test/pkg.zip",
                 "digest": "sha256:" + digest}
        self.assertEqual(
            update.resolve_expected_sha256({"notes": "", "assets": []}, asset),
            digest)
        sums = ("%s  pkg.zip\n" % digest).encode()
        asset = {"name": "pkg.zip", "url": "https://example.test/pkg.zip",
                 "digest": ""}
        release = {"notes": "", "assets": [{
            "name": "SHA256SUMS.txt",
            "url": "https://example.test/SHA256SUMS.txt"}]}
        opener = FakeOpener({"https://example.test/SHA256SUMS.txt": sums})
        self.assertEqual(
            update.resolve_expected_sha256(release, asset, opener), digest)

    def test_rejects_http_download_outside_loopback(self):
        with self.assertRaises(update.UpdateError):
            update.download_asset("http://example.com/pkg.zip", "/tmp/x",
                                  "a" * 64)


class ExtractionTests(unittest.TestCase):
    def test_windows_zip_ok(self):
        data = make_windows_zip("0.8.1")
        with tempfile.TemporaryDirectory() as directory:
            archive = os.path.join(directory, "pkg.zip")
            with open(archive, "wb") as handle:
                handle.write(data)
            dest = os.path.join(directory, "new")
            update.extract_windows_zip(archive, dest, "0.8.1")
            self.assertTrue(os.path.isfile(
                os.path.join(dest, "python38", "pythonw.exe")))
            self.assertEqual(update.read_package_version(dest), "0.8.1")

    def test_windows_zip_traversal_rejected(self):
        data = make_windows_zip("0.8.1", extra={"mihome-pc/../evil.txt": b"x"})
        with tempfile.TemporaryDirectory() as directory:
            archive = os.path.join(directory, "pkg.zip")
            with open(archive, "wb") as handle:
                handle.write(data)
            with self.assertRaises(update.UpdateError):
                update.extract_windows_zip(
                    archive, os.path.join(directory, "new"), "0.8.1")

    def test_windows_zip_version_mismatch_rejected(self):
        data = make_windows_zip("0.8.0")
        with tempfile.TemporaryDirectory() as directory:
            archive = os.path.join(directory, "pkg.zip")
            with open(archive, "wb") as handle:
                handle.write(data)
            with self.assertRaises(update.UpdateError):
                update.extract_windows_zip(
                    archive, os.path.join(directory, "new"), "0.8.1")

    def test_linux_tar_ok_and_only_payload(self):
        data = make_linux_tar("0.8.1")
        with tempfile.TemporaryDirectory() as directory:
            archive = os.path.join(directory, "pkg.tar.gz")
            with open(archive, "wb") as handle:
                handle.write(data)
            dest = os.path.join(directory, "new")
            update.extract_linux_tar(archive, dest, "0.8.1")
            self.assertTrue(os.path.isfile(
                os.path.join(dest, "mihome_pc", "__init__.py")))
            self.assertFalse(os.path.exists(os.path.join(dest, "install.sh")))

    def test_linux_tar_symlink_rejected(self):
        link = tarfile.TarInfo("lib/mihome_pc/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        data = make_linux_tar("0.8.1", extra_members=[(link, None)])
        with tempfile.TemporaryDirectory() as directory:
            archive = os.path.join(directory, "pkg.tar.gz")
            with open(archive, "wb") as handle:
                handle.write(data)
            with self.assertRaises(update.UpdateError):
                update.extract_linux_tar(
                    archive, os.path.join(directory, "new"), "0.8.1")


class ManagerFlowTests(unittest.TestCase):
    def _build(self, directory, body_sha=True, exit_recorder=None):
        version = "0.8.0-rc.3"
        asset_name = "pc-controller-%s-portable-win64.zip" % version
        package = make_windows_zip(version)
        release = release_for(version, asset_name, package,
                              body_sha=body_sha)
        feed = "https://example.test/releases"
        download = "https://example.test/download/" + asset_name
        opener = FakeOpener({
            feed: json.dumps([release]),
            download: package,
        })
        spawned = []
        exited = []

        def spawn(staging, backup, target_version):
            spawned.append((staging, backup, target_version))
            # Simulate the helper writing its result marker after the swap.
            state_file = os.path.join(directory, "data", "updates",
                                      "state.txt")
            os.makedirs(os.path.dirname(state_file), exist_ok=True)
            with open(state_file, "w", encoding="ascii") as handle:
                handle.write("phase=done\nfrom=0.8.0-rc.2\nto=%s\n" % version)

        manager = update.UpdateManager(
            data_dir=os.path.join(directory, "data"),
            root=os.path.join(directory, "app"),
            current_version="0.8.0-rc.2",
            port=12345,
            platform_name="win32",
            bits=64,
            feed_url=feed,
            opener=opener,
            spawn_helper=spawn,
            exit_fn=(lambda: exited.append(0)) if exit_recorder is None
            else exit_recorder,
            temp_base=directory,
            install_kind="win")
        return manager, spawned, exited, version

    def test_check_then_install_then_restart_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, spawned, exited, version = self._build(directory)
            snap = manager.check(force=True)
            self.assertTrue(snap["has_update"])
            self.assertEqual(snap["latest"]["version"], version)
            self.assertEqual(snap["latest"]["highlights"][0], "修复了示例问题")
            self.assertTrue(snap["can_install"])
            snap = manager.start_install()
            self.assertTrue(snap["busy"])
            deadline = time.time() + 5
            while time.time() < deadline and not spawned:
                time.sleep(0.05)
            self.assertEqual(len(spawned), 1)
            staging, backup, target = spawned[0]
            self.assertEqual(target, version)
            self.assertTrue(os.path.isfile(os.path.join(
                staging, "mihome_pc", "update.py")))
            self.assertIn(".new-", staging)
            self.assertIn(".old-", backup)
            snap = manager.snapshot()
            self.assertEqual(snap["state"], "restarting")
            self.assertEqual(snap["progress"], 100)
            deadline = time.time() + 5
            while time.time() < deadline and not exited:
                time.sleep(0.05)
            self.assertEqual(exited, [0])
            # New process sees the finished marker and shows the banner once.
            new_manager = update.UpdateManager(
                data_dir=os.path.join(directory, "data"),
                root=os.path.join(directory, "app"),
                current_version=version, port=12345,
                platform_name="win32", bits=64, install_kind="win")
            snap = new_manager.snapshot()
            self.assertEqual(snap["current_version"], version)
            self.assertEqual(snap["just_updated"]["from"], "0.8.0-rc.2")
            self.assertEqual(snap["just_updated"]["to"], version)
            acked = new_manager.acknowledge()
            self.assertIsNone(acked["just_updated"])

    def test_hash_mismatch_aborts(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, spawned, exited, _version = self._build(
                directory, body_sha=False)
            manager.check(force=True)
            # Body has no hash -> refuse before downloading/spawning.
            manager.start_install()
            deadline = time.time() + 5
            while time.time() < deadline and manager.snapshot()["state"] != "error":
                time.sleep(0.05)
            snap = manager.snapshot()
            self.assertEqual(snap["state"], "error")
            self.assertIn("SHA-256", snap["error"])
            self.assertEqual(spawned, [])
            self.assertEqual(exited, [])
            self.assertFalse(snap["busy"])

    def test_wrong_hash_aborts(self):
        with tempfile.TemporaryDirectory() as directory:
            version = "0.8.0-rc.3"
            asset_name = "pc-controller-%s-portable-win64.zip" % version
            package = make_windows_zip(version)
            release = release_for(version, asset_name, package, body_sha=False)
            release["assets"][0]["digest"] = "sha256:" + "0" * 64
            feed = "https://example.test/releases"
            download = "https://example.test/download/" + asset_name
            opener = FakeOpener({feed: json.dumps([release]), download: package})
            manager = update.UpdateManager(
                data_dir=os.path.join(directory, "data"),
                root=os.path.join(directory, "app"),
                current_version="0.8.0-rc.2", port=12345,
                platform_name="win32", bits=64, feed_url=feed, opener=opener,
                spawn_helper=lambda *a: self.fail("should not spawn"),
                exit_fn=lambda: self.fail("should not exit"),
                temp_base=directory, install_kind="win")
            manager.check(force=True)
            manager.start_install()
            deadline = time.time() + 5
            while time.time() < deadline and manager.snapshot()["state"] != "error":
                time.sleep(0.05)
            snap = manager.snapshot()
            self.assertEqual(snap["state"], "error")
            self.assertIn("SHA-256", snap["error"])

    def test_unsupported_reports_reason_and_refuses_install(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = update.UpdateManager(
                data_dir=directory, root=os.path.join(directory, "dev"),
                current_version="0.8.0-rc.2", install_kind="",
                unsupported_reason="源码运行模式不支持客户端内自动更新")
            snap = manager.check(force=True)
            self.assertFalse(snap["supported"])
            self.assertIn("源码运行", snap["reason"])
            with self.assertRaises(update.UpdateError):
                manager.start_install()


class UpdateApiTests(unittest.TestCase):
    def test_status_check_and_install_endpoints(self):
        from mihome_pc.web import server as web_server
        from test_web import ServerFixture

        version = "0.8.0-rc.3"
        asset_name = "pc-controller-%s-portable-win64.zip" % version
        package = make_windows_zip(version)
        release = release_for(version, asset_name, package)
        feed = "https://example.test/releases"
        download = "https://example.test/download/" + asset_name
        opener = FakeOpener({feed: json.dumps([release]), download: package})

        with tempfile.TemporaryDirectory() as directory:
            old_data_dir = web_server._data_dir
            web_server._data_dir = lambda: directory
            fixture = ServerFixture().start()
            try:
                spawned = []

                def spawn(staging, backup, target_version):
                    spawned.append(target_version)

                manager = update.UpdateManager(
                    data_dir=directory,
                    root=os.path.join(directory, "app"),
                    current_version="0.8.0-rc.2",
                    port=fixture.port,
                    platform_name="win32", bits=64,
                    feed_url=feed, opener=opener, spawn_helper=spawn,
                    exit_fn=lambda: None, temp_base=directory,
                    install_kind="win")
                fixture.server.update_manager = manager

                status = fixture.get("/api/update/status")
                self.assertEqual(status["current_version"], "0.8.0-rc.2")
                self.assertTrue(status["supported"])
                self.assertFalse(status["has_update"])

                status = fixture.get("/api/status")
                self.assertTrue(status.get("version"))

                checked = fixture.post("/api/update/check", {"force": True})
                self.assertTrue(checked["has_update"])
                self.assertEqual(checked["latest"]["version"], version)
                self.assertEqual(checked["latest"]["highlights"],
                                 ["修复了示例问题", "增加了示例功能"])
                self.assertTrue(checked["can_install"])

                started = fixture.post("/api/update/install", {})
                self.assertTrue(started["busy"] or
                                started["state"] in ("restarting", "error"))
                deadline = time.time() + 5
                while time.time() < deadline and not spawned:
                    time.sleep(0.05)
                self.assertEqual(spawned, [version])

                acked = fixture.post("/api/update/ack", {})
                self.assertIsNone(acked["just_updated"])
            finally:
                fixture.stop()
                web_server._data_dir = old_data_dir


if __name__ == "__main__":
    unittest.main()
