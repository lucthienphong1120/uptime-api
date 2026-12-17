# uptime-api

[![CI](https://github.com/lucthienphong1120/uptime-api/actions/workflows/ci.yml/badge.svg)](https://github.com/lucthienphong1120/uptime-api/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-%3E%3D3.10-blue)
![Uptime Kuma](https://img.shields.io/badge/Uptime%20Kuma-1.23.x%20%7C%202.x-green)
![License](https://img.shields.io/badge/license-MIT-lightgrey)

Declarative Infrastructure-as-Code (IaC) CLI for **Uptime Kuma 1.23.x and 2.x**.  
Define tags, notifications, groups, and monitors in YAML using **human-readable names** instead of numeric IDs, preview diffs with `plan`, apply idempotently with `apply`, and export live state with `export`.

## Compatibility

| `uptime-api` | Uptime Kuma | Status |
|---|---|---|
| `v2.1.x` | **1.23.x** and **2.x** (CI runs against 1.23.17 and 2.5.13) | **Active** |
| `v3.0.x` | 3.x (API key login) | Planned, once Uptime Kuma 3.0 is stable |
| `v1.0.0` | 1.x, original `api.py` script | Frozen, replaced by `v2.1` |

The server version is detected at login. Fields that only exist in Uptime Kuma 2.x, such as `ping_count` or `conditions`, are rejected with a clear error on 1.23.x.

## Installation

```bash
pip install "git+https://github.com/lucthienphong1120/uptime-api.git@v2.1.0"
```

Or for local development:

```bash
pip install -e ".[dev]"
```

## Quick Start

1. Set credentials via environment variables (recommended for CI/Ansible):

```bash
export UPTIME_KUMA_URL="http://127.0.0.1:3001"
export UPTIME_KUMA_USERNAME="admin"
export UPTIME_KUMA_PASSWORD="your-password"
export TELEGRAM_BOT_TOKEN="123456:ABC-DEF"
export TELEGRAM_CHAT_ID="-1001234567890"
```

2. Create `monitors.yml`:

```yaml
version: 2
managed_tag: managed-by:uptime-api

tags:
  - name: env:prod
    color: "#16a34a"

notifications:
  - name: telegram-ops
    type: telegram
    telegramBotToken: ${TELEGRAM_BOT_TOKEN}
    telegramChatID: ${TELEGRAM_CHAT_ID}

groups:
  - name: Web Apps
    description: Public HTTPS endpoints

monitors:
  - name: example-web
    type: http
    url: https://example.com
    interval: 60
    expiryNotification: true
    group: Web Apps
    tags: [env:prod]
    notifications: [telegram-ops]
```

3. Validate, preview, and apply:

```bash
uptime-api validate -f monitors.yml
uptime-api plan -f monitors.yml --detailed-exitcode
uptime-api apply -f monitors.yml
```

Running `uptime-api plan` or `uptime-api apply` a second time produces **0 changes**.

## Key Features & Safety Model

- **Directory support:** `-f config/` merges all `*.yml` and `*.yaml` files in alphabetical order.
- **Name-based references:** Monitors reference `group`, `tags`, and `notifications` by name. Duplicate names on Uptime Kuma fail fast instead of guessing.
- **Safe ownership & `--prune`:**
  - Every monitor and group managed by `uptime-api` receives the `managed_tag` (`managed-by:uptime-api` by default).
  - If a manual monitor already exists with the same name as a YAML entry, `apply` updates it and attaches `managed_tag`.
  - `--prune` only deletes monitors and groups that carry `managed_tag`. Manual ones are never deleted, and a managed group that still holds a manual monitor is kept.
- **Undeclared fields are left alone**, with these exceptions: omitting `active`, `group`, `notifications` or `tags` on a monitor means active, no group, no notifications, and only the managed tag. This also applies to a manual monitor you adopt.
- **Typos fail early:** `validate` rejects unknown monitor and group fields (Kuma itself ignores them silently on edit). Field names are the ones Kuma uses, for example `retryInterval`, `ignoreTls`, `accepted_statuscodes`.
- **CI / Ansible friendly:** `--detailed-exitcode` returns `2` when changes are detected/applied (`0` when in sync, `1` on error, including usage errors). `--json` outputs machine-readable plans.
- **Secret masking:** `plan` and `apply` never print secrets. `export` replaces each one with its own `${KUMA_<NAME>_<FIELD>}` placeholder (pass `--reveal-secrets` to opt out). Detection goes by field name and URL, so review an export before publishing it.
- **Out of scope:** status pages, maintenance, proxies, Docker hosts, remote browsers and settings; manage them in the Uptime Kuma UI. Monitors refer to them by numeric ID (`docker_host`, `proxyId`, `remote_browser`).

## Migrating

### From the v1 script

| v1 `api.py` | Now |
|---|---|
| `-eA`, `-eM`, `-eT`, `-eN` | `uptime-api export -o kuma.yml` |
| `-iA`, `-iM`, `-iT`, `-iN` | `uptime-api apply -f kuma.yml` |
| JSON files exported by v1 | `uptime-api convert --monitors monitors.json --tags tags.json --notify notify.json -o kuma.yml` |
| `-a auth.txt`, `-t token.txt` | `UPTIME_KUMA_USERNAME` + `UPTIME_KUMA_PASSWORD`, or `UPTIME_KUMA_TOKEN` |
| `-l` (list) | `uptime-api export` |
| `-d` (delete everything) | `apply --prune` with an empty `monitors: []`; only deletes what `uptime-api` manages |
| `-k` (clear statistics) | Not supported: use the Uptime Kuma UI |

### From one server to another, including Uptime Kuma 1.23 to 2.x

```bash
uptime-api export --url http://old:3001 -o kuma.yml
# set the ${KUMA_...} variables listed in kuma.yml, then:
uptime-api plan  --url http://new:3001 -f kuma.yml
uptime-api apply --url http://new:3001 -f kuma.yml
```
