# Changelog

All notable changes to NITREWRITTEN are documented here. This project follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [1.0.2] - Unreleased

### Changed

- Vault: no se guarda en caché un catálogo incompleto; se muestra progreso y aviso.
- Vault: el detalle usa el autor del catálogo cuando el valor parseado falta.
- Application version updated to 1.0.2.

## [1.0.1] - Unreleased

### Added

- MIT license, security reporting policy, contributor guide, and bug/feature issue templates.
- Monthly Dependabot updates and Ruff checks in CI.
- Windows executable and packaged CLI smoke checks in CI.

### Changed

- Application version updated to 1.0.1.
- PyInstaller moved to the development requirements; build workflows continue to install it explicitly.

## [1.0] - 2026-12-13

### Added

- Basic mode with a minimal Install / Play / Quit launcher.
- CLI parity for application operations, including cleanup and profile save/apply.
- GUI and CLI reporting for files skipped during installation without `--force`.

### Changed

- Archive extraction now stages files in a temporary directory, enforces per-file and total size limits, and moves files to the destination only after validation.

### Fixed

- Settings saves reload configuration from disk, preserving splash settings changed through other paths.
- Profile and mod actions report success only when the operation completes; profile errors are shown rather than treated as success.