# Changelog

All notable changes to NITREWRITTEN are documented here. This project follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [1.1.0] - Unreleased

### Added

- ERF V1.0 reader for MOD/HAK/ERF containers, selective resource extraction, and a GFF V3.2 module inspector for module name, ordered haks and custom TLK.
- `inspect` and `hak-conflicts` CLI commands and GUI tools; duplicate resources report the winning hak according to NWN load priority.
- Preview-first dependency plans using declared requirements, missing module haks/TLK, and Vault requirements/links. CLI execution requires `--yes`; failed dependency transactions move installed files to `.nwnmods/trash/`.
- Vault update notifications and confirmed reinstall plans that retain the previous version and downloaded archive in `.nwnmods/trash/`.
- Shareable JSON packs for active Vault-linked mods and group/profile order. Packs contain no binaries, local paths, author fields or notes.
- English/Spanish GUI text tables and a persisted language selector; English remains the default.

### Changed

- Vault catalog rows include normalized `Updated` dates where their precision can be interpreted; ambiguous relative month/year values are omitted rather than guessed.
- Vault project pages and images use bounded, same-host HTTPS requests serialized with a minimum 0.3-second interval.
- Application version updated to 1.1.0.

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