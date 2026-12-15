# Changelog

## Unreleased

- Wait up to 15 seconds for DNS before starting the backend, so a proxy started at login before the network is up still downloads its model list. Otherwise it rejected newer models such as `gpt-6.3-astra` with `unknown provider` for up to 3 hours. `repair`, Start, Restart and enabling launch at login add the wait to existing units.
- Use CLIProxyAPI's v8 management API for accounts, sign-in, quota checks, client keys, API providers, routing and backend validation before upstream retires `/v0/management` on 2027-01-01. Older backends keep the v0 routes. Every v8 route used already exists in the pinned v8.0.13. See [management API contracts](docs/management-api.md).
- Guard v8 list writes for client keys and providers with `If-Match` when the backend offers ETags (v8.0.31+), and confirm every change with a fresh read.
- Detect GitHub Copilot sign-in on CLIProxyAPI v8.1.0+ (`-copilot-login`, v8 provider `copilot`).
- Declare the `showExtraLimits` and `quotaAlerts` settings in the manifest with defaults, labels and descriptions, add a widget description, and list the widget under AI.
- Poll status every 60 seconds instead of 20 while the popup is closed; opening it still refreshes immediately. Honour reduced motion on Omarchy 4.5+.
- Make the real-backend tests pass on CLIProxyAPI v7.2.154, v8.0.13 and v8.1.27.
- Fix theme colours on Qt 6.12. QtQuick's own `Color` helper shadowed Omarchy's `Color` singleton, so accents such as the "% left" figures, the limit meter, the bar icon's active colour and the provider-icon contrast check came out undefined. The widget and the preview harness now use `Commons.Color`, and the native smoke lane passes again.
- Refine the popup design without changing its layout. Tabs become one segmented track whose selection slides between pages. Account cards are softer, with a subtle hover. Limit meters are thinner, ease to each reading and turn warning/urgent at 25%/10% left. Section titles are quiet small caps. Pages fade in. Every animation runs under 250 ms and turns off with Omarchy's reduced-motion setting.

## 0.1.4

- Fix generated systemd WorkingDirectory syntax so fresh installations can start.
- Repair the known quoted directory from older service files before Start, Restart, or enabling launch at login. Preserve custom service settings, credentials, and the backend; back up the original unit and retry safely if daemon-reload fails.
- Add a standalone `repair` command and seven regression tests, including validation with the real systemd unit parser.

## 0.1.3

- Anchor both supported backend archive digests in the plugin snapshot.
- Bound checksum/archive downloads, total gzip expansion, and declared/actual executable sizes.
- Validate raw tar headers and reject unexpected names, extensions, links, sparse files, duplicates, and trailing payloads before installing.
- Preserve the existing executable on any validation failure; expand automated coverage to 51 tests.

## 0.1.2

- Align the popup header with built-in Omarchy panels using PanelHero and the robot icon.
- Replace the running/stopped button with Omarchy’s native toggle, with keyboard and accessibility support.
- Keep the power switch usable when the service is active but its API is unavailable; guard clicks during service transitions.
- Refresh Limits and Accounts screenshots with concealed email labels.

## 0.1.1

- Copy endpoint and API key immediately, without blocking proxy controls.
- Keep cached limits visible when the backend is stopped or unavailable, including after a shell reload.
- Serialize sign-in session updates and ignore stale UI poll results after sign-in actions.
- Keep private sign-in URLs out of timeout errors and detach browser-launch output streams.
- Skip malformed quota records and preserve other accounts' results when one account fails.
- Reject redirects in authenticated local API requests.
- Serialize API-provider additions from OmaProxy instances.
- Expand coverage to 39 Python tests, including isolated backend routing and provider-management checks, plus JavaScript display tests.

## 0.1.0

Initial native Omarchy plugin with Limits, Accounts, and Settings; provider icons; plan labels; click-to-reveal email privacy; and a local CLIProxyAPI user service.
