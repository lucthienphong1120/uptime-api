# Changelog

All notable changes to this project will be documented in this file.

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
