# Changelog

All notable changes to this project will be documented in this file.

## [2.1.0] - 2026-12-17

### Added
- Uptime Kuma 1.23.x support: the server version is detected at login. This replaces the v1 `api.py` script.
- Clear errors for fields that need Uptime Kuma 2.x and for unsupported server versions.
- CI runs the integration tests against Uptime Kuma 1.23.17 and 2.5.13.

### Changed
- Documentation is in English only, with a migration guide from v1.

## [2.0.0] - 2026-12-17

### Added
- Declarative YAML configuration (`validate`, `plan`, `apply`, `export`, `convert`) for Uptime Kuma 2.5.x.
- Thin Socket.IO client built on `python-socketio` with isolated `auth` module.
- Support for single YAML file or directory (`-f dir/`), `${ENV_VAR}` substitution, and name-based references.
- Managed-tag ownership (`managed-by:uptime-api`), auto-adoption of matching manual monitors, and safe `--prune`.
- `--detailed-exitcode` and `--json` flags for CI and Ansible integration.
- GitHub Actions CI running unit tests and real Uptime Kuma `2.5.13` integration tests.

### Changed
- Replaced `uptime-kuma-api` (frozen at `v1.0.0`) with direct `python-socketio` client.
