# Management API contracts (v8 and legacy v0)

CLIProxyAPI announced that its built-in `/v0/management` API will be
**retired on January 1, 2027 at 00:00 UTC**
([README notice](https://github.com/router-for-me/CLIProxyAPI#readme), first
published in [v8.1.25](https://github.com/router-for-me/CLIProxyAPI/releases/tag/v8.1.25)).
OmaProxy therefore talks to every backend that offers it through the v8
management API, and keeps v0 only for older backends that predate v8.

Every v8 route listed here already exists in the pinned
[v8.0.13](https://github.com/router-for-me/CLIProxyAPI/blob/v8.0.13/internal/api/server_management_v8.go).
The migration does not require a new backend pin, which matters while automatic
installs are withheld ([security assessment](backend-security.md)). Remote
servers are the most exposed case, because they can update their backend
independently of OmaProxy.

## Choosing a contract

`scripts/management.py` asks the backend which contract it serves with one
read of a safe scalar:

```text
GET /v8/management/config/config-version  ->  8      v8 backend
                                          ->  404/405 older backend, use v0
                                          ->  other   error is reported, no fallback
```

The probe never reads credentials or the whole configuration. `routing.py`
already used the same read before this change. Rejected credentials (401/403)
are reported as before, so a misconfigured remote server is never silently
treated as a v0 server.

The bridge (`scripts/omaproxy.py`) caches the answer for each connection for
the lifetime of one command. Status polling, the most frequent command, adds
one read per run over the selected local or remote connection. The modules for client keys, providers and routing
detect the contract lazily, only when they actually talk to the backend.

## Route map

| Feature | v8 route | Legacy v0 route |
| --- | --- | --- |
| Account list, status, quota refresh, remote connection test | `GET /credentials` | `GET /auth-files` |
| Pause or resume an account | `PATCH /credentials/status` | `PATCH /auth-files/status` |
| Start browser sign-in | `GET /oauth/auth-url?provider=<id>` | `GET /<provider>-auth-url` |
| Sign-in progress | `GET /oauth/status` | `GET /get-auth-status` |
| Cancel sign-in | `DELETE /oauth/session` | `DELETE /oauth-session` |
| Pasted callback URL | `POST /oauth/callback` | `POST /oauth-callback` |
| Provider quota lookups | `POST /requests/api-call` | `POST /api-call` |
| Named client keys | `/config/access/api-keys` | `/api-keys` |
| API providers | `/config/api-keys/openai-compatibility` | `/openai-compatibility` |
| Routing settings | `/config/routing` | `/routing/strategy` and retry scalars |
| Diagnostics | `/observability/...`, `/credentials` | unchanged, see [diagnostics](diagnostics.md) |

For the operational routes in the first seven rows, the v8 route uses the same
backend handler as the v0 route, so request and response bodies are identical.
Call sites keep their historical relative names (`api("auth-files")`). The
bridge maps them through one table, `V8_ROUTES`. A relative name without a v8
mapping raises an error on v8 backends instead of quietly calling v0.

### Sign-in provider ids

v8 selects the provider with a query parameter, and its ids differ from the v0
route names: `claude` (v0: `anthropic`), `codex`, `antigravity`, `kimi`, `xai`,
and `copilot` (CLIProxyAPI v8.1.0+). Gemini and Qwen have no v8 browser
sign-in; OmaProxy says so instead of calling a missing route. The pasted
callback keeps the v0 names, which both contracts accept for the same handler.

## Config-backed lists: client keys and providers

The v8 config API addresses YAML keys, never array items:
[lists are replaced whole](https://github.com/router-for-me/CLIProxyAPI/blob/v8.0.13/internal/api/handlers/management/config_v8.go).
The v0 per-item operations have no v8 equivalent: `PATCH {old,new}` and
`DELETE ?value=` for keys, and per-name `PATCH`/`DELETE` for providers. On v8,
every mutation follows the same pattern:

1. Hold the existing local `management.lock`, unchanged from before.
2. Read the list. v8.0.31 and newer backends also return an `ETag`.
3. Write the list from that read with the one change applied. Send
   `If-Match: <etag>` when the backend offered one; a concurrent writer then
   makes the write fail with `412 Precondition Failed` instead of being
   overwritten.
4. Read the list again. Success is reported only when that read-back confirms
   the change. This is the same confirmation step OmaProxy already used for v0.

When a read returns no ETag (including on v8.0.13), OmaProxy reads the list
again immediately before writing and stops if it changed. Another management
client can still write between that final read and the PUT. Avoid simultaneous
edits from different clients on these backends. The connection-specific lock
serializes the panel and CLI commands on this machine for the same connection.

Shape differences are translated at the module boundary, so validation and
confirmation logic is shared:

- Client keys: v8 returns a bare list, while v0 wraps it as `{"api-keys": [...]}`.
  A v8 config without `access.api-keys` answers 404, which means no keys.
- Providers: v8 calls the credential list `keys`; v0 calls it
  `api-key-entries`. v8 reads add display-only `auth_index` fields, which are
  stripped before comparison and never written back. v8 requires a `keys` list
  on every provider, including an empty one.

As with the routing PATCH OmaProxy already sent on v8, the first successful v8
config write migrates a legacy `config.yaml` to the v8 layout. Comments and
unrelated settings are preserved; the real-backend tests check both. Backend
rollback restores the configuration snapshot taken with the previous executable.

## Routing on v8

On v8, routing is read only from `/config/routing`. Fields that are absent
report the backend's effective defaults, the same values the v0 GETs returned:
strategy `round-robin`, retry counters `0`, affinity TTL `1h`. Every routing
control stays editable through the single v8 PATCH, even when the subtree does
not exist yet.

## Backend updates

`running_version` and the isolated validation sandbox
([backend updates](backend-updates.md)) check `/v8/management/credentials`
first. They fall back to `/v0/management/auth-files` only after a 404, so
validating or rolling back to an older executable still works.

## Verification

```sh
python3 -m unittest discover -s tests -v
OMAPROXY_TEST_BINARY=/path/to/cli-proxy-api python3 -m unittest discover -s tests -v
```

`tests/test_management_v8.py` uses a fake v8 backend that fails the test on
any `/v0` request. It covers route mapping, single detection, ETag/If-Match
writes and refused stale writes, shape translation, routing defaults, sign-in
provider ids and the Copilot flag. Its real-backend lane runs client-key,
provider and routing mutations against an isolated backend and asserts that no
`/v0/management` request was made. On backends that send ETags, it also
checks that the backend refuses a stale `If-Match`.

The complete suite passed against three official Linux amd64 builds, each
verified against its published SHA-256:

| Backend | Contract | Result |
| --- | --- | --- |
| v7.2.154 | v0 only | 238 tests, v8 lanes skipped |
| v8.0.13 (pinned) | v8 without ETags | 238 tests, ETag lane skipped |
| v8.1.27 (latest, announces v0 retirement) | v8 with ETags | 238 tests |

These runs used the scripts' isolated listeners and mock upstreams. They did
not use real accounts or send prompts to a provider.
