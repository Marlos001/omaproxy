"""The v8 management contract: CLIProxyAPI retires /v0/management on 2027-01-01.

Fakes model a v8 backend that refuses every /v0 request, so a missed call site
fails loudly. The real-backend test at the end runs against OMAPROXY_TEST_BINARY.
"""
import copy
import fcntl
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import backend_updates
import client_keys
import management
import omaproxy
import providers
import routing


def http_error(route, code):
    return urllib.error.HTTPError(route, code, "fixture", {}, io.BytesIO())


class V8Backend:
    """A config-backed v8 server with ETags. Any /v0 route is a test failure."""

    def __init__(self, etags=True):
        self.etags, self.revision, self.calls = etags, 1, []
        self.config = {"access": {"api-keys": ["fake-primary-secret", "fake-unmanaged-secret"]},
                       "api-keys": {"openai-compatibility": [
                           {"name": "first", "base-url": "https://example.test/v1",
                            "keys": [{"api-key": "fake-secret", "weight": 4}],
                            "models": [{"name": "model-a", "alias": "alias-a"}], "headers": {"x": "fake-header"}},
                           {"name": "second", "base-url": "https://other.test/v1",
                            "keys": [{"api-key": "other-secret"}], "models": []}]},
                       "routing": {"strategy": "fill-first", "retry": {"request-retry": 2}}}

    def node(self, route):
        parts = route.removeprefix(management.V8 + "config/").split("/")
        parent = self.config
        for part in parts[:-1]:
            parent = parent.setdefault(part, {})
        return parent, parts[-1]

    def __call__(self, route, method="GET", body=None, response_headers=None, headers=None):
        self.calls.append((route, method, copy.deepcopy(body), dict(headers or {})))
        if route.startswith(management.V0):
            raise AssertionError("v0 request on a v8 backend: " + route)
        if route == management.PROBE:
            return 8
        if not route.startswith(management.V8 + "config/"):
            raise AssertionError(route)
        tag = f'"rev-{self.revision}"'
        if response_headers is not None and self.etags:
            response_headers["ETag"] = tag
        parent, key = self.node(route)
        if method == "GET":
            if key not in parent:
                raise http_error(route, 404)
            value = copy.deepcopy(parent[key])
            if key == "openai-compatibility":
                # Like the real backend, reads carry display-only auth indexes.
                for entry in value:
                    for credential in entry["keys"]:
                        credential["auth_index"] = "fixture-index"
            return value
        if headers and headers.get("If-Match") not in (None, tag):
            raise http_error(route, 412)
        if method == "PUT":
            parent[key] = copy.deepcopy(body)
        elif method == "PATCH":
            parent.setdefault(key, {}).update(copy.deepcopy(body))
        else:
            raise AssertionError(method)
        self.revision += 1
        return {"status": "ok", "config-version": 8}

    def writes(self):
        return [call for call in self.calls if call[1] != "GET"]


class ContractDetectionTests(unittest.TestCase):
    def test_v8_backend_is_detected_with_one_safe_read(self):
        calls = []
        self.assertTrue(management.is_v8(lambda route: calls.append(route) or 8))
        self.assertEqual(calls, [management.PROBE])

    def test_missing_route_means_v0_and_other_errors_propagate(self):
        for code in (404, 405):
            def api(route, code=code):
                raise http_error(route, code)
            self.assertFalse(management.is_v8(api))
        def rejected(route):
            raise http_error(route, 401)
        with self.assertRaises(urllib.error.HTTPError) as error:
            management.is_v8(rejected)
        error.exception.close()

    def test_etag_lookup_ignores_case(self):
        self.assertEqual(management.etag({"Etag": '"a"'}), '"a"')
        self.assertEqual(management.etag(None), "")


class BridgeRouteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.config = Path(temp.name)
        for name, value in (("CONFIG", self.config), ("DATA", self.config / "data")):
            override = patch.object(omaproxy, name, value)
            override.start()
            self.addCleanup(override.stop)
        omaproxy.private_write(self.config / "settings.json", json.dumps(
            {"port": 18317, "management_key": "fake-management", "api_key": "fake-client", "providers": []}))
        omaproxy._CONTRACTS.clear()
        self.addCleanup(omaproxy._CONTRACTS.clear)

    def serve(self, v8=True):
        urls = []
        def request(url, key=None, method="GET", body=None, **kwargs):
            urls.append((url, method))
            if url.endswith(management.PROBE):
                if v8:
                    return 8
                raise http_error(url, 404)
            return {"files": []}
        return urls, patch.object(omaproxy, "request", side_effect=request)

    def test_relative_routes_map_to_v8_and_detection_runs_once(self):
        urls, fake = self.serve()
        with fake:
            omaproxy.api("auth-files")
            omaproxy.api("auth-files/status", "PATCH", {"name": "x", "disabled": True})
            omaproxy.api("get-auth-status?state=abc")
            omaproxy.api("api-call", "POST", {})
        base = "http://127.0.0.1:18317"
        self.assertEqual(urls, [(base + management.PROBE, "GET"),
                                (base + "/v8/management/credentials", "GET"),
                                (base + "/v8/management/credentials/status", "PATCH"),
                                (base + "/v8/management/oauth/status?state=abc", "GET"),
                                (base + "/v8/management/requests/api-call", "POST")])

    def test_older_backends_keep_v0_routes(self):
        urls, fake = self.serve(v8=False)
        with fake:
            omaproxy.api("auth-files/status", "PATCH", {"name": "x"})
        self.assertEqual(urls[-1], ("http://127.0.0.1:18317/v0/management/auth-files/status", "PATCH"))

    def test_unexpected_version_never_reaches_legacy_routes(self):
        for value in (None, {}, "8", 9, 8.0):
            with self.subTest(value=value), patch.object(omaproxy, "request", return_value=value) as request:
                with self.assertRaises(ValueError):
                    omaproxy.api("auth-files/status", "PATCH", {"name": "x"})
                self.assertEqual(request.call_count, 1)
                request.side_effect = [http_error(routing.V8_ROUTING, 404), value]
                with self.assertRaises(ValueError):
                    routing.read_settings(omaproxy.api)
                self.assertEqual(request.call_count, 3)

    def test_remote_legacy_add_holds_same_lock_as_panel_mutations(self):
        cfg = {"mode": "remote", "base_url": "https://example.test", "management_key": "fixture"}
        directory = omaproxy.state_dir(cfg)
        directory.mkdir(parents=True)
        with (directory / "management.lock").open("w") as contender:
            def check_lock(*args, **kwargs):
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return {"message": "added"}
            with patch.object(omaproxy, "settings", return_value=cfg), \
                    patch.object(providers, "upsert_provider", side_effect=check_lock):
                omaproxy.custom_provider({"name": "new", "key": "fake", "models": "m"})
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_unmapped_relative_route_fails_instead_of_using_v0(self):
        urls, fake = self.serve()
        with fake, self.assertRaisesRegex(ValueError, "no v8 management route"):
            omaproxy.api("openai-compatibility")
        self.assertFalse(any("/v0/" in url for url, _ in urls))

    def test_only_conditional_write_headers_are_forwarded(self):
        captured = {}
        class Opener:
            def open(self, req, timeout):
                captured.update(req.header_items())
                raise http_error(req.full_url, 412)
        with patch.object(omaproxy.urllib.request, "build_opener", return_value=Opener()):
            with self.assertRaises(urllib.error.HTTPError) as error:
                omaproxy.request("http://127.0.0.1:1/x", "key", "PUT", [],
                                 headers={"If-Match": '"rev-1"', "Authorization": "Bearer other"})
            error.exception.close()
        self.assertEqual(captured["If-match"], '"rev-1"')
        self.assertEqual(captured["Authorization"], "Bearer key")

    def test_remote_base_url_rejects_v8_management_suffix(self):
        with self.assertRaisesRegex(ValueError, "/v8/management"):
            omaproxy.validate_base_url("https://proxy.example.test/v8/management")

    def test_v8_sign_in_uses_oauth_auth_url_with_v8_provider_ids(self):
        for provider, v8_id in (("claude", "claude"), ("github-copilot", "copilot")):
            routes = []
            def api(route, *args, **kwargs):
                routes.append(route)
                return 8 if route == management.PROBE else {"url": "https://auth.example.test/x", "state": "s"}
            (self.config / "oauth-session.json").unlink(missing_ok=True)
            with patch.object(omaproxy, "api", side_effect=api), patch.object(omaproxy, "run"):
                omaproxy.auth_action("auth-start", provider)
            self.assertEqual(routes[-1], f"/v8/management/oauth/auth-url?provider={v8_id}&is_webui=true")
            session = json.loads((self.config / "oauth-session.json").read_text())
            # Callbacks keep the historical provider names, which both contracts accept.
            self.assertEqual(session["route"], omaproxy.AUTH_ROUTES[provider])

    def test_v8_sign_in_refuses_providers_without_a_v8_flow(self):
        with patch.object(omaproxy, "api", return_value=8) as api:
            with self.assertRaisesRegex(ValueError, "browser sign-in"):
                omaproxy.auth_action("auth-start", "qwen")
        api.assert_called_once_with(management.PROBE)


class ProviderFlagTests(unittest.TestCase):
    def test_copilot_uses_the_current_flag_and_keeps_the_legacy_one(self):
        def copilot(flags):
            return next(row for row in omaproxy.provider_capabilities(flags) if row["id"] == "github-copilot")
        self.assertEqual(copilot({"copilot-login"}), {"id": "github-copilot", "name": "GitHub Copilot",
                                                      "flag": "copilot-login", "available": True})
        self.assertEqual(copilot({"github-copilot-login"})["flag"], "github-copilot-login")
        self.assertFalse(copilot({"codex-login"})["available"])

    def test_backend_updates_share_the_same_capability_rules(self):
        rows = backend_updates.provider_capabilities(omaproxy, {"flags": {"copilot-login", "codex-login"}})
        self.assertEqual({row["id"] for row in rows if row["available"]}, {"github-copilot", "codex"})


class ClientKeyV8Tests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "client-keys.json"
        self.salt, self.primary = "fake-management-salt", "fake-primary-secret"

    def test_create_and_revoke_rewrite_the_fresh_list_with_if_match(self):
        backend = V8Backend()
        created = client_keys.create_key(backend, self.path, self.salt, "editor", self.primary)
        self.assertTrue(created["client_key"]["active"])
        keys = backend.config["access"]["api-keys"]
        self.assertEqual(keys[:2], ["fake-primary-secret", "fake-unmanaged-secret"])
        self.assertEqual(len(keys), 3)
        put = backend.writes()[-1]
        self.assertEqual((put[0], put[1], put[3]), (client_keys.V8_ROUTE, "PUT", {"If-Match": '"rev-1"'}))
        client_keys.revoke_key(backend, self.path, self.salt, "editor", self.primary)
        self.assertEqual(backend.config["access"]["api-keys"], ["fake-primary-secret", "fake-unmanaged-secret"])
        self.assertNotIn("fake-", json.dumps(created))

    def test_concurrent_change_is_refused_and_never_reported_as_success(self):
        backend = V8Backend()
        original = backend.__call__
        def racing(route, method="GET", body=None, response_headers=None, headers=None):
            if method == "PUT":
                backend.revision += 1  # Another writer saved first.
            return original(route, method, body, response_headers, headers)
        with self.assertRaisesRegex(ValueError, "not confirmed"):
            client_keys.create_key(racing, self.path, self.salt, "editor", self.primary)
        self.assertEqual(len(backend.config["access"]["api-keys"]), 2)

    def test_changed_lists_without_etags_are_not_overwritten(self):
        backend = V8Backend(etags=False)
        def changed(route, *args, **kwargs):
            result = backend(route, *args, **kwargs)
            if route == client_keys.V8_ROUTE:
                backend.config["access"]["api-keys"].append("other")
            elif route == providers.V8_ROUTE:
                backend.config["api-keys"]["openai-compatibility"][1]["disabled"] = True
            return result
        with self.assertRaises(ValueError):
            client_keys.create_key(changed, self.path, self.salt, "editor", self.primary)
        with self.assertRaises(ValueError):
            providers.remove_provider(changed, "first")
        self.assertEqual(backend.writes(), [])

    def test_missing_key_list_is_empty_and_backends_without_etags_still_work(self):
        backend = V8Backend(etags=False)
        del backend.config["access"]
        self.assertEqual(client_keys.list_keys(backend, self.path, self.salt), {"client_keys": []})
        client_keys.create_key(backend, self.path, self.salt, "editor", self.primary)
        self.assertEqual(len(backend.config["access"]["api-keys"]), 1)
        self.assertEqual(backend.writes()[-1][3], {})


class ProviderV8Tests(unittest.TestCase):
    def test_listing_translates_keys_and_hides_auth_indexes_and_secrets(self):
        result = providers.list_providers(V8Backend())
        first = result["custom_providers"][0]
        self.assertEqual(first["credential_count"], 1)
        self.assertEqual(first["credentials"][0]["weight"], 4)
        self.assertNotIn("secret", json.dumps(result))
        self.assertNotIn("auth_index", json.dumps(result))

    def test_edit_rewrites_list_in_v8_shape_and_preserves_unrelated_providers(self):
        backend = V8Backend()
        before = copy.deepcopy(backend.config["api-keys"]["openai-compatibility"][1])
        providers.upsert_provider(backend, {"name": "first", "url": "https://new.test/v1", "key": ""})
        put = backend.writes()[-1]
        self.assertEqual((put[0], put[1], put[3]), (providers.V8_ROUTE, "PUT", {"If-Match": '"rev-1"'}))
        saved = backend.config["api-keys"]["openai-compatibility"]
        self.assertEqual(saved[0]["base-url"], "https://new.test/v1")
        self.assertEqual(saved[0]["keys"], [{"api-key": "fake-secret", "weight": 4}])
        self.assertEqual(saved[0]["headers"], {"x": "fake-header"})
        self.assertEqual(saved[1], before)
        self.assertTrue(all("api-key-entries" not in entry for entry in saved))
        self.assertNotIn("auth_index", json.dumps(saved))

    def test_create_with_weight_and_remove(self):
        backend = V8Backend()
        providers.upsert_provider(backend, {"name": "added", "url": "http://127.0.0.1:2/v1",
                                            "key": "fake-added", "models": "m", "weight": 2}, weights_supported=True)
        added = backend.config["api-keys"]["openai-compatibility"][-1]
        self.assertEqual(added["keys"], [{"api-key": "fake-added", "weight": 2}])
        result = providers.remove_provider(backend, "added")
        self.assertEqual([entry["name"] for entry in result["custom_providers"]], ["first", "second"])
        self.assertEqual(len(backend.config["api-keys"]["openai-compatibility"]), 2)


class RoutingV8Tests(unittest.TestCase):
    def test_v8_routing_never_reads_v0_and_reports_effective_defaults(self):
        backend = V8Backend()
        result = routing.read_settings(backend, "v8.0.13")
        self.assertTrue(result["v8_config"])
        self.assertEqual(result["values"]["strategy"], "fill-first")
        self.assertEqual(result["values"]["request-retry"], 2)
        self.assertEqual(result["values"]["max-retry-credentials"], 0)
        self.assertTrue(all(result["capabilities"][field] for field in ("strategy",) + routing.SCALARS))

    def test_v8_config_without_routing_subtree_is_still_editable(self):
        backend = V8Backend()
        del backend.config["routing"]
        result = routing.read_settings(backend, "v8.0.13")
        self.assertEqual(result["values"]["strategy"], "round-robin")
        self.assertTrue(result["capabilities"]["strategy"])


class RunningVersionTests(unittest.TestCase):
    def test_running_version_prefers_v8_and_falls_back_on_404(self):
        cfg = {"port": 18317, "management_key": "fake"}
        for v8 in (True, False):
            urls = []
            def request(url, key, timeout, response_headers):
                urls.append(url)
                if "/v8/" in url and not v8:
                    raise http_error(url, 404)
                response_headers["X-CPA-VERSION"] = "8.0.13"
                return {"files": []}
            self.assertEqual(backend_updates.running_version(request, cfg), "v8.0.13")
            self.assertEqual(urls[0], "http://127.0.0.1:18317/v8/management/credentials")
            self.assertEqual(len(urls), 1 if v8 else 2)


@unittest.skipUnless(os.environ.get("OMAPROXY_TEST_BINARY"), "set OMAPROXY_TEST_BINARY for isolated backend tests")
class RealBackendV8Tests(unittest.TestCase):
    def test_v8_backends_receive_no_v0_management_requests(self):
        from test_routing import isolated_backend
        with tempfile.TemporaryDirectory() as temp, isolated_backend() as (api, config):
            if not management.is_v8(api):
                self.skipTest("backend predates the v8 management API")
            routes = []
            def recording(route, *args, **kwargs):
                routes.append(route)
                return api(route, *args, **kwargs)
            path = Path(temp) / "client-keys.json"
            client_keys.create_key(recording, path, "fake-management-key", "editor", "fake-client-key")
            client_keys.revoke_key(recording, path, "fake-management-key", "editor", "fake-client-key")
            providers.upsert_provider(recording, {"name": "added", "url": "http://127.0.0.1:2/v1",
                                                  "key": "fake-added-key", "models": "added-model"})
            providers.remove_provider(recording, "added")
            routing.update_settings(recording, {"strategy": "fill-first"}, "v8.0.13")
            self.assertTrue(routes)
            self.assertEqual([route for route in routes if route.startswith(management.V0)], [])
            self.assertIn("fake-upstream-key", config.read_text())

    def test_stale_etag_is_refused_when_the_backend_supports_it(self):
        from test_routing import isolated_backend
        with isolated_backend() as (api, _):
            if not management.is_v8(api):
                self.skipTest("backend predates the v8 management API")
            headers = {}
            keys = api(client_keys.V8_ROUTE, response_headers=headers)
            tag = management.etag(headers)
            if not tag:
                self.skipTest("backend predates v8 config ETags (v8.0.31)")
            api(client_keys.V8_ROUTE, "PUT", keys + ["fake-other-writer"], headers={"If-Match": tag})
            with self.assertRaises(urllib.error.HTTPError) as error:
                api(client_keys.V8_ROUTE, "PUT", keys, headers={"If-Match": tag})
            self.assertEqual(error.exception.code, 412)
            error.exception.close()
            self.assertIn("fake-other-writer", api(client_keys.V8_ROUTE))


if __name__ == "__main__":
    unittest.main()
