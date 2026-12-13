![NITREWRITTEN Banner](resources/banner-readme-v2.png)

# NITREWRITTEN
### The definitive Mod Manager for Neverwinter Nights

NITREWRITTEN was created with a single purpose, to give Linux users a reliable, modern mod manager for Neverwinter Nights (Enhanced Edition and Diamond). It runs natively on Linux and is also available for Windows.

Built with a focus on simplicity and reliability, it keeps your game clean while offering advanced features for power users.

---

## 1. KEY FEATURES

1. **Streamlined Installation**: Drop any archive (.zip, .7z, .rar, .tar.gz) or individual game file (.hak, .tlk, .mod) and let the manager handle the directory structure automatically. 7-Zip is bundled — no external tools needed.
2. **Neverwinter Vault Integration**: Browse, search, and download thousands of projects directly within the app, complete with images and detailed descriptions.
3. **Advanced Conflict Engine**: Identify overlapping files between different mods to prevent game instability and ensure the correct content loads.
4. **Safe Clean Up**: Preview and move unmanaged files to a recovery folder (`.nwnmods/trash/`). Files are moved to trash rather than permanently deleted. Saves and characters are protected by default.
5. **Dark Mode & Modern UI**: A clean, responsive interface with full support for Dark Mode.
6. **Robust Backup System**: One-click character and save-game backups.
7. **Multi-Platform Native Performance**: Native Linux support (AppImage) plus Windows executable.
8. **Module Inspector**: Read MOD/HAK/ERF resources and inspect module metadata, required haks and custom TLK.
9. **HAK Conflict Analysis**: Find duplicate resources and see which hak has priority.

### Additional features

- **Save manager per mod**: switch, archive and restore save folders without ever deleting them.
- **Dependencies**: declare `requires` between mods; enable/disable checks them (`--force` to override).
- **Adopt existing installs**: register files you installed by hand, snapshot the original game files and restore them later.
- **Mod metadata**: notes, rating, author, version and Vault URL per mod, with search.
- **Groups**: organize mods into groups and enable/disable them together.
- **BIK to WBM conversion**: converts BIK movies for Enhanced Edition using FFmpeg (optional).
- **Steam Workshop**: detect and import EE Workshop subscriptions.
- **Export / import**: share individual mods or whole profiles as files.
- **Folder aliases**: redirect content folders (e.g. `hak`) to custom locations.
- **Per-installation settings**: separate preferences per detected game installation.
- **Character explorer & portraits**: browse `localvault` characters and portraits.
- **Playtime log**: tracks your play time per mod (recovered after a crash).
- **NWN log review**: after launching the game, errors found in the NWN log are reported.
- **Game start screen**: change the NWN:EE main menu background (`gui_pre_bknd3`) from Settings; the previous image is always kept in `.nwnmods/trash/`.
- **App splash screen**: optional image shown while the app starts (configure it in Settings or with the `splash` command).
- **Basic mode**: a minimal Install / Play / Quit launcher (switch to Advanced anytime).
- **Dependency planning**: preview `requires`, missing module content and Vault-linked requirements before installing; explicit confirmation is required to execute.
- **Vault updates**: compare installed Vault projects with their `Updated` dates and reinstall only after confirmation, keeping the previous version in trash.
- **Shareable mod packs**: export/import Vault URLs, versions, and group/profile order as JSON without binaries or local paths.
- **Languages**: choose English or Spanish in Settings; English is the default.

---

## Screenshots

### Neverwinter Vault browser

![Vault browser with project search results and selected project details](docs/screenshots/vault-browser.png)

### Mod management

![Mod management view showing an active mod and its installation source](docs/screenshots/mod-management.png)

### Profiles

![Profiles view for saving and switching between sets of active mods](docs/screenshots/profiles.png)

---

## 2. QUICK START

### Linux Users (AppImage)
1. Download `NITREWRITTEN-x86_64.AppImage` from the [Releases](https://github.com/soulh34rt/NITREWRITTEN/releases) page.
2. Make it executable: `chmod +x NITREWRITTEN-x86_64.AppImage`.
3. Run it. No installation required.

### Windows Users
1. Download `NITREWRITTEN.exe` from the [Releases](https://github.com/soulh34rt/NITREWRITTEN/releases) page.
2. Run the executable. No installation required.

The `.exe` is not signed, so Windows SmartScreen may show a warning. Choose **More info → Run anyway** to continue. SHA-256 digests for release assets can be verified on each release page.

---

## 3. DEVELOPER SETUP (Source Code)

If you prefer to run from source or contribute:

1. Clone the repository.
2. On Linux, install `python3-tk` first (for Debian/Ubuntu: `sudo apt install python3-tk`). Install development dependencies:
   ```bash
   pip install -r requirements-dev.txt
   ```
3. Run the tests and linter:
   ```bash
   python -m pytest -q
   ruff check .
   ```
4. Launch the application:
   ```bash
   python nwnmods.py
   ```

### Architecture

The application logic lives entirely in the `nwnmods` package (`config`, `detection`,
`files`, `erf`, `vault`, `library`, `dependencies`, `updates`, `packs`, `texts`, `gui`, `cli`). `nwnmods.py` is a thin entry-point
wrapper that calls `nwnmods.cli.main`; `python -m nwnmods` works the same way.
The migration from the original monolith is complete; see
`docs/MODULE_SPLIT.md` for the module breakdown.
---

## 4. COMMAND LINE INTERFACE

Everything the GUI does is also available from the terminal, 46 commands in total (`python nwnmods.py <command>` or `python -m nwnmods <command>`):

| Command | Description |
|---------|-------------|
| `gui` | Launch the graphical interface (default) |
| `detect` | Show detected game installations |
| `about` | Show version, author and third-party credits |
| `install <archive-or-project-url>` | Install a mod (`--name`, `--force`, `--with-deps`, `--file-url`; dependency mode previews by default, add `--yes` to execute) |
| `inspect <module.mod>` | Inspect module name and required haks/TLK, with installation status |
| `hak-conflicts <module|hak...>` | List duplicate `(resref, type)` resources and the winning hak |
| `deps <mod>` | Preview a mod's declared, module, and Vault-description dependencies |
| `updates` | List installed Vault projects with newer update dates |
| `update <mod>` | Preview an update; add `--yes` to reinstall with a backup in trash |
| `export-pack <name>` | Export active Vault-linked mods and group/profile order as JSON |
| `import-pack <file>` | Preview a pack import; add `--yes` to install and restore its layout |
| `enable` / `disable` / `remove` | Manage installed mods (`--force` bypasses dependency checks) |
| `list` / `conflicts` / `search` | Inspect the library |
| `backup` / `restore` | Backup and restore saves, characters and vaults |
| `launch` | Start the game (records playtime) |
| `adopt` / `snapshot` / `restore-original` / `changed` / `unmanaged` | Manage pre-existing installs and the original snapshot |
| `cleanup` | Preview unmanaged files; `--yes` moves them to `.nwnmods/trash/` (saves, localvault, servervault and dmvault are never touched) |
| `profile-save <name>` / `profile-apply <name>` | Save the currently active mod set as a profile, or apply a saved one |
| `note` / `rate` / `meta` | Edit mod metadata |
| `group` | Create and manage mod groups |
| `saves` | List, switch, archive or restore save sets per mod |
| `startscreen` | Show, set or restore the game start screen (`status`, `set <image>`, `restore`) |
| `splash` | Configure the app splash screen (`status`, `set <image>`, `ms <n>`, `off`) |
| `chars` / `portraits` | Browse characters and portraits |
| `playtime` | Show playtime report per mod |
| `workshop list` / `workshop import` | Steam Workshop items (EE) |
| `convert-bik` | Convert BIK movies to WBM (requires FFmpeg) |
| `export` / `import` | Export or import a mod as a file |
| `export-profile` / `import-profile` | Export or import a profile |
| `alias` | Manage folder aliases |
| `extmap` | Show or reset the extension map |

Use `--help` on any command for details.

---

## 5. CONTRIBUTING

Contributions are welcome! If you find a bug or have a feature request, please open an issue or submit a pull request. See [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md), and [License](#license).

---

*NITREWRITTEN is an independent project and is not affiliated with Beamdog, Bioware or Wizards of the Coast.*

## Credits & Licenses

- 7-Zip is used for archive extraction (LGPL). See `resources/tools/License.txt`.
- 7-Zip homepage: https://www.7-zip.org/
- unRAR: optional `.rar` extraction via the external `unrar` command-line tool (not bundled).
- FFmpeg: optional BIK to WBM conversion for the Enhanced Edition (not bundled; install separately).
- Neverwinter Vault (https://neverwintervault.org/) is the source of the project catalog and images shown in the Vault tab.
- NIT (Neverwinter Nights Mod Installer Tool) by Surazal is the original tool that inspired this project: https://neverwintervault.org/project/nwn1/other/tool/neverwinter-nights-mod-installer-tool-nit
- Full third-party license texts: see [`THIRD_PARTY_LICENSES`](THIRD_PARTY_LICENSES).

### About

**NITREWRITTEN** — The definitive Mod Manager for Neverwinter Nights.
Made by **ada_dev**. Repository: https://github.com/soulh34rt/NITREWRITTEN

Run `nwnmods about` (or `nwnmods --version`) for the same information from the CLI, or use the **About** button in Settings.

*Neverwinter Nights is a trademark of Wizards of the Coast. NITREWRITTEN is an independent project and is not affiliated with Beamdog, Bioware or Wizards of the Coast.*

## License

NITREWRITTEN is licensed under the [MIT License](LICENSE). Third-party tools and libraries, including 7-Zip, retain their own licenses; see [THIRD_PARTY_LICENSES](THIRD_PARTY_LICENSES).
