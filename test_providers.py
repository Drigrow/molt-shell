import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import providers
import store


class Providers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for change in (
            patch.object(store, "DB", Path(temp.name) / "test.sqlite"),
            patch.dict(os.environ, MOLT_API="", MOLT_MODEL="", MOLT_KEY=""),
        ):
            change.start()
            self.addCleanup(change.stop)
        self.path = providers.config_path()
        self.url = "https://example.org/v1"
        self.profile = dict(url=self.url, key="mock-secret", models=["a", "b"])
        self.config = dict(profiles={"demo": self.profile}, active=["demo", "a"])

    def wizard(self, inputs, responses, key=""):
        output = io.StringIO()
        with (
            patch.object(providers.sys.stdin, "isatty", return_value=True),
            patch("builtins.input", side_effect=inputs),
            patch.object(providers.getpass, "getpass", return_value=key),
            patch.object(providers, "request", side_effect=responses) as api,
            redirect_stdout(output),
        ):
            providers.setup()
        self.assertNotIn(self.profile["key"], output.getvalue())
        return api

    def test_discovery_follows_encoded_cursors_and_keeps_claude_headers(self):
        profile = dict(self.profile, url=providers.PRESETS["claude"])
        first = dict(
            data=[None, {}, {"id": "z"}, {"id": "Bearer mock-secret"}, {"id": "mock-secret"}],
            has_more=True, last_id="z/+&",
        )
        last = dict(data=[{"id": "z"}, {"id": "a"}, {"id": "bad\n"}], has_more=False)
        with patch.object(providers.urllib.request, "build_opener") as opener:
            receive = opener.return_value.open
            receive.return_value.__enter__.return_value.read.side_effect = [
                json.dumps(page).encode() for page in (first, last)
            ]
            self.assertEqual(providers.discover(profile), ["a", "z"])
        requests = [call.args[0] for call in receive.call_args_list]
        self.assertEqual([req.full_url for req in requests], [
            profile["url"] + "/models", profile["url"] + "/models?after_id=z%2F%2B%26"
        ])
        for req in requests:
            self.assertEqual(req.get_header("X-api-key"), profile["key"])
            self.assertEqual(req.get_header("Anthropic-version"), "2023-06-01")
            self.assertFalse(req.has_header("Authorization"))

    def test_discovery_never_saves_a_partial_or_looping_list(self):
        page = dict(data=[{"id": "a"}], nextPageToken="next")
        with patch.object(providers, "request", return_value=page) as api:
            with self.assertRaises(ValueError):
                providers.discover(self.profile)
            self.assertEqual(api.call_count, 2)
            self.assertEqual(api.call_args.args[1], "/models?pageToken=next")
        with patch.object(providers, "request", return_value=dict(page, has_more=True)):
            with self.assertRaises(ValueError):
                providers.discover(self.profile)

    def test_empty_catalog_allows_manual_numeric_id_and_preserves_cache(self):
        providers.save(self.config)
        probe = {"choices": [{"message": {"content": "OK"}}]}
        api = self.wizard(["6", self.url, "demo", "123", "y"], [{"data": []}, probe])
        self.assertEqual(api.call_args.args[2]["model"], "123")
        self.assertEqual(api.call_args.args[0]["key"], self.profile["key"])
        self.assertEqual(providers.catalog(), dict(
            active="demo:123", models=["demo:123", "demo:a", "demo:b"]
        ))

    def test_wrong_key_cancel_and_endpoint_collision_preserve_original_file(self):
        providers.save(self.config)
        original = self.path.read_bytes()
        inputs = ["6", self.url, "demo", "other"]
        with self.assertRaisesRegex(ValueError, "probe failed"):
            self.wizard(inputs + ["y"], [PermissionError(), PermissionError()], "wrong")
        self.assertEqual(self.path.read_bytes(), original)
        self.wizard(inputs + ["n"], [TimeoutError()])
        self.assertEqual(self.path.read_bytes(), original)
        with self.assertRaisesRegex(providers.ModelError, "another endpoint"):
            self.wizard(["6", "https://other.example/v1", "demo"], [])
        self.assertEqual(self.path.read_bytes(), original)

    def test_qualified_selection_never_uses_a_different_profile_or_just_its_name(self):
        self.config["profiles"]["alt"] = dict(
            self.profile, models=["a", "vendor/m:free", "demo:a", "beta"]
        )
        providers.save(self.config)
        original = self.path.read_bytes()
        with patch.object(providers, "chat", return_value="OK") as chat:
            for target in ("a", "alt", "demo:", "alt:e", "demo:beta", "unknown:a"):
                with self.subTest(target=target), self.assertRaises(providers.ModelError):
                    providers.select(target)
            chat.assert_not_called()
            self.assertEqual(self.path.read_bytes(), original)
            self.assertEqual(providers.select("demo:a"), "demo:a")
            self.assertEqual(providers.select("  vendor/m:free "), "alt:vendor/m:free")
            self.assertEqual(providers.select("alt:BET"), "alt:beta")
            self.assertEqual(chat.call_count, 3)

    def test_env_is_live_without_saving_its_key_or_pinning_a_stale_id(self):
        self.config["active"] = ["env", "old"]
        self.path.write_text(json.dumps(self.config))
        with patch.dict(os.environ, MOLT_API=self.url, MOLT_MODEL="now", MOLT_KEY="env-secret"):
            self.assertEqual(providers.catalog()["active"], "env:now")
            with patch.object(providers, "chat", return_value="OK") as chat:
                providers.select("demo:a")
                self.assertEqual(providers.select("env:now"), "env:now")
                self.assertNotIn("env-secret", self.path.read_text())
                os.environ["MOLT_MODEL"] = "next"
                providers.complete("system", "test")
                self.assertEqual(chat.call_args.args[1], "next")
                self.assertEqual(chat.call_args.args[0]["key"], "env-secret")
        self.assertEqual(providers.catalog()["active"], "local")
        with patch.dict(os.environ, MOLT_API=self.url, MOLT_MODEL="now"):
            providers.select("local")
            self.assertEqual(providers.catalog()["active"], "local")

    def test_corrupt_profiles_fail_closed_even_if_env_is_available(self):
        malformed = [
            b"{", b"\xff", b"null", b'{"profiles":{}}',
            b'{"profiles":[],"active":null}',
            b'{"profiles":{},"active":["missing","m"]}',
            b'{"profiles":{"demo":null},"active":[]}',
            b'{"profiles":{},"active":"env"}',
        ]
        for changes in (dict(key=None), dict(key="bad\nvalue"), dict(models="a"),
                        dict(url="http://example.org"), dict(models=[{}])):
            malformed.append(json.dumps(dict(
                profiles={"demo": dict(self.profile, **changes)}, active=[]
            )).encode())
        with (
            patch.dict(os.environ, MOLT_API=self.url, MOLT_MODEL="fallback"),
            patch.object(providers, "request") as api,
        ):
            for raw in malformed:
                with self.subTest(raw=raw):
                    self.path.write_bytes(raw)
                    self.assertEqual(providers.catalog()["active"], "local")
                    self.assertIn("error", providers.catalog())
                    with self.assertRaises(providers.ConfigError):
                        providers.select("local")
                    with self.assertRaises(providers.ConfigError):
                        self.wizard(["1"], [])
                    self.assertEqual(self.path.read_bytes(), raw)
            api.assert_not_called()

    def test_settings_replaced_during_probe_are_not_overwritten(self):
        providers.save(self.config)
        updated = dict(self.config, active=[])
        with patch.object(providers, "chat", side_effect=lambda *_: providers.save(updated)):
            with self.assertRaisesRegex(providers.ConfigError, "settings changed"):
                providers.select("demo:b")
        self.assertEqual(json.loads(self.path.read_bytes()), updated)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_failed_replace_and_transport_errors_do_not_expose_keys(self):
        providers.save(self.config)
        previous = self.path.read_bytes()
        with (
            patch.object(providers, "chat", return_value="OK"),
            patch.object(providers.os, "replace", side_effect=PermissionError("mock-secret")),
            self.assertRaises(providers.ConfigError) as failure,
        ):
            providers.select("demo:b")
        self.assertNotIn("mock-secret", str(failure.exception))
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        with (
            patch.object(providers, "request", side_effect=ValueError("Bearer mock-secret")),
            self.assertRaises(providers.ModelError) as failure,
        ):
            providers.complete("system", "test")
        self.assertNotIn("mock-secret", str(failure.exception))
