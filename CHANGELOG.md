# Changelog

This file records the changes in each NITREWRITTEN release. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [1.1.0] - 2026-12-13

### added

The ERF reader lists resources in MOD, HAK, and ERF containers and can read a selected resource. The module inspector reads GFF module metadata, including the module name, ordered hak requirements, and custom TLK. The `inspect` and `hak-conflicts` commands and GUI tools report module requirements and duplicate hak resources, including the hak that wins by load priority.

Dependency plans combine declared requirements, missing module haks or TLK files, and requirements found in Vault project details. Plans are shown before installation; CLI execution requires `--yes`. Failed dependency installs roll back the files installed during that operation.

The app can check Vault-linked mods for newer update dates and prepare a confirmed reinstall. It also exports and imports JSON packs containing Vault project references and group/profile layout, without mod binaries or local paths. The GUI language selector supports English and Spanish, with English as the default.

### changed

Vault catalog rows now include normalized `Updated` dates when the source provides a date that can be interpreted. Relative month or year values remain unset when they are ambiguous. Vault project and image requests are limited to HTTPS on the Vault host and run in series with a minimum interval.

The application version is 1.1.0.

## [1.0.2] - 2026-12-13

### changed

The Vault catalog now reports progress and warns when results are incomplete. Incomplete results are not saved as a complete cache. In project details, the author from the catalog is used when the parsed author is missing.

The application version is 1.0.2.

## [1.0.1] - 2026-12-13

### added

The repository gained an MIT license, a security reporting policy, contributor instructions, and bug and feature request templates. CI now runs Ruff and includes Windows executable and CLI smoke checks. Dependabot checks GitHub Actions and Python dependencies monthly.

### changed

PyInstaller moved to the development requirements; release builds continue to install it explicitly. The application version is 1.0.1.

## [1.0] - 2026-12-13

### added

Basic mode provides an Install, Play, and Quit launcher. The CLI covers the app's library operations, including cleanup and profile save/apply. The GUI and CLI report files skipped during installation when `--force` is not used.

### changed

Archive extraction stages files in a temporary directory, checks per-file and total size limits, and moves files to the destination only after validation.

### fixed

Settings saves reload configuration from disk so splash settings changed elsewhere are preserved. Profile and mod actions report success only when the operation completes, and profile errors are shown instead of being reported as success.