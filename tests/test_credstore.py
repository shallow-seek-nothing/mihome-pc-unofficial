"""Credential storage tests: envelope, migration, DPAPI and passToken rotation."""
import json
import os
import sys
import tempfile
import unittest
from http.cookiejar import CookieJar

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mihome_pc import credstore  # noqa: E402
from mihome_pc.xiaomi import auth  # noqa: E402


class EnvelopeTests(unittest.TestCase):
    def test_seal_and_unseal_roundtrip_with_fake_protector(self):
        payload = {"user_id": "1", "pass_token": "secret-value"}
        sealed = credstore.seal(
            payload, protector=lambda raw: b"FAKE:" + raw[::-1])
        self.assertEqual(sealed["format"], 2)
        self.assertEqual(sealed["protection"], "dpapi-user")
        self.assertNotIn("pass_token", json.dumps(sealed))
        plain = credstore.unseal(
            sealed,
            unprotector=lambda blob: blob[len(b"FAKE:"):][::-1])
        self.assertEqual(plain, payload)

    def test_legacy_plaintext_is_accepted(self):
        stored = {"user_id": "1", "service_token": "t"}
        self.assertEqual(credstore.unseal(stored), stored)

    def test_unknown_protection_rejected(self):
        with self.assertRaises(credstore.CredentialStoreError):
            credstore.unseal({"protection": "magic", "data": "x"})

    def test_corrupt_envelope_rejected(self):
        with self.assertRaises(credstore.CredentialStoreError):
            credstore.unseal({"format": 2, "protection": "dpapi-user",
                              "data": "!!!not-base64!!!"})

    def test_unprotector_failure_is_wrapped(self):
        sealed = credstore.seal({"user_id": "1"}, protector=lambda raw: b"x")
        with self.assertRaises(credstore.CredentialStoreError):
            credstore.unseal(sealed, unprotector=lambda blob: b"\xff")

    def test_seal_without_protector_keeps_plain_payload(self):
        payload = {"user_id": "1"}
        self.assertEqual(credstore.seal(payload, protector=None), payload)


@unittest.skipUnless(sys.platform.startswith("win"), "DPAPI is Windows-only")
class DpapiTests(unittest.TestCase):
    def test_dpapi_roundtrip(self):
        blob = credstore.protect(b"hello-secret")
        self.assertNotIn(b"hello-secret", blob)
        self.assertEqual(credstore.unprotect(blob), b"hello-secret")

    def test_dpapi_rejects_tampered_blob(self):
        blob = bytearray(credstore.protect(b"hello-secret"))
        blob[len(blob) // 2] ^= 0xFF
        with self.assertRaises(credstore.CredentialStoreError):
            credstore.unprotect(bytes(blob))

    def test_save_encrypts_and_load_roundtrips(self):
        credentials = auth.Credentials(
            user_id="42", c_user_id="cu", service_token="SERVICE",
            ssecurity="SSEC", pass_token="PASS", device_id="dev", sid="mijia")
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "credentials.json")
            auth.save_credentials(credentials, path)
            with open(path, encoding="utf-8") as handle:
                raw = handle.read()
            self.assertNotIn("PASS", raw)
            self.assertNotIn("SERVICE", raw)
            parsed = json.loads(raw)
            self.assertEqual(parsed.get("protection"), "dpapi-user")
            loaded = auth.load_credentials(path)
            self.assertEqual(loaded.to_dict(), credentials.to_dict())

    def test_legacy_plaintext_is_migrated_on_load(self):
        credentials = auth.Credentials(
            user_id="42", service_token="SERVICE", pass_token="LEGACY-PASS")
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "credentials.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(credentials.to_dict(), handle)
            loaded = auth.load_credentials(path)
            self.assertEqual(loaded.pass_token, "LEGACY-PASS")
            with open(path, encoding="utf-8") as handle:
                raw = handle.read()
            self.assertNotIn("LEGACY-PASS", raw)
            self.assertEqual(json.loads(raw).get("protection"), "dpapi-user")
            # A second load of the protected file is still fine.
            self.assertEqual(auth.load_credentials(path).pass_token,
                             "LEGACY-PASS")


class PosixPermissionTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Windows uses ACLs, not POSIX modes")
    def test_private_directory_and_file_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            nested = os.path.join(directory, "data")
            path = os.path.join(nested, "credentials.json")
            auth.save_credentials(auth.Credentials(user_id="1"), path)
            self.assertEqual(os.stat(nested).st_mode & 0o777, 0o700)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)


class RotatedPassTokenTests(unittest.TestCase):
    def test_refresh_keeps_rotated_pass_token(self):
        class CookieTransport:
            def __init__(self):
                self.cookies = CookieJar()
                self.calls = 0

            def get(self, url, data=None, headers=None, timeout=None):
                self.calls += 1
                if self.calls == 1:
                    return auth.Response(
                        url, auth.SAFE_PREFIX + json.dumps({
                            "code": 0, "location": "https://account.xiaomi.com/sts",
                            "ssecurity": "NEW-SSEC"}),
                        {})
                auth._seed_cookies(self, url, {
                    "serviceToken": "NEW-SERVICE", "passToken": "ROTATED"})
                return auth.Response(url, auth.SAFE_PREFIX + json.dumps({}), {})

        credentials = auth.Credentials(
            user_id="42", c_user_id="cu", service_token="OLD",
            ssecurity="OLD-SSEC", pass_token="ORIGINAL", device_id="dev",
            sid="mijia")
        refreshed = auth.refresh_service_token(credentials, CookieTransport())
        self.assertEqual(refreshed.service_token, "NEW-SERVICE")
        self.assertEqual(refreshed.pass_token, "ROTATED")
        self.assertEqual(refreshed.ssecurity, "NEW-SSEC")
        self.assertEqual(refreshed.user_id, "42")

    def test_refresh_keeps_old_pass_token_when_not_rotated(self):
        credentials = auth.Credentials(
            user_id="42", service_token="OLD", pass_token="ORIGINAL",
            device_id="dev", sid="mijia")

        class CookieTransport:
            def __init__(self):
                self.cookies = CookieJar()
                self.calls = 0

            def get(self, url, data=None, headers=None, timeout=None):
                self.calls += 1
                if self.calls == 1:
                    return auth.Response(
                        url, auth.SAFE_PREFIX + json.dumps({
                            "code": 0, "location": "https://account.xiaomi.com/sts"}),
                        {})
                auth._seed_cookies(self, url, {"serviceToken": "NEW"})
                return auth.Response(url, auth.SAFE_PREFIX + json.dumps({}), {})

        refreshed = auth.refresh_service_token(credentials, CookieTransport())
        self.assertEqual(refreshed.pass_token, "ORIGINAL")
        self.assertEqual(refreshed.service_token, "NEW")


if __name__ == "__main__":
    unittest.main()
