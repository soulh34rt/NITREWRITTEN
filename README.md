![NITREWRITTEN](resources/banner-readme-v2.png)

# NITREWRITTEN
NITREWRITTEN is a mod manager for Neverwinter Nights: Enhanced Edition and Diamond on Linux and Windows. I maintain it as a one-person project inspired by [NIT](https://neverwintervault.org/project/nwn1/other/tool/neverwinter-nights-mod-installer-tool-nit) by Surazal. It is independent and is not affiliated with NIT or its creator, Beamdog, BioWare, or Wizards of the Coast.

NIT is a Windows-only tool. I started this project to have a native option for Linux; it also runs on Windows.

## what it does

NITREWRITTEN installs and manages NWN mods, compares overlapping files, and lets you save and apply profiles. Removing a managed mod moves its files to `.nwnmods/trash/`; cleanup previews unmanaged files and moves them there instead of deleting them. Save and character folders are protected during cleanup.

The Vault tab browses and searches the Neverwinter Vault catalog. The module inspector reads module metadata and lists its ordered hak requirements and custom TLK. HAK analysis reports duplicate resources and which hak takes priority. Dependency plans combine declared mod requirements, missing module content, and Vault project requirements. They are shown before installation, and execution requires confirmation.

For installed Vault projects, the app can report newer update dates and prepare a reinstall plan. It does not update mods on its own, and it keeps the previous version in trash. Shareable JSON packs carry Vault project references and group/profile layout, not mod files or local paths. The GUI text can be set to English or Spanish in Settings; English is the default.

Version 1.1.0 added several areas that had not been part of earlier releases. Most tests for the new module and dependency features use synthetic files, and the Vault tests use mocked responses. Reports based on real modules and mods are especially useful.

## screenshots

![Vault browser](docs/screenshots/vault-browser.png)

![Mod management](docs/screenshots/mod-management.png)

![Profiles](docs/screenshots/profiles.png)

## download and installation

The current release is [1.1.0](https://github.com/soulh34rt/NITREWRITTEN/releases/tag/1.1.0). The Linux download is `NITREWRITTEN-x86_64.AppImage`; make it executable with `chmod +x NITREWRITTEN-x86_64.AppImage` and run it. The Windows download is `NITREWRITTEN.exe`. It is not signed, so SmartScreen may show a warning. Choose More info, then Run anyway. SHA-256 values for the release assets are available on each release page.

## developer setup

The project requires Python 3.10 or later. On Linux, install `python3-tk` before running the GUI. Clone the repository, create a virtual environment, activate it, and install the development requirements:

```sh
git clone https://github.com/soulh34rt/NITREWRITTEN.git
cd NITREWRITTEN
python -m venv .venv
```

On Linux, activate the environment with `source .venv/bin/activate`. In Windows PowerShell, use `.venv\Scripts\Activate.ps1`. Then run:

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
ruff check .
python -m nwnmods
```

`python nwnmods.py` starts the same application as `python -m nwnmods`. The application code is in the `nwnmods` package; `nwnmods.py` is an entry point.

## command line

The current parser exposes 46 commands at the top level. Some commands, such as `workshop`, `alias`, and `group`, have subcommands. Run `python -m nwnmods --help` or use `--help` on a command for its arguments.

| command | what it does |
| --- | --- |
| `gui`, `detect`, `about` | Open the GUI, find game installations, or show version and credits. |
| `install`, `enable`, `disable`, `remove` | Install and manage mods. Dependency installs preview by default; `--yes` executes the plan. |
| `inspect`, `hak-conflicts`, `deps` | Inspect a module, compare hak resources, or preview dependencies. |
| `updates`, `update` | List Vault update dates or preview an update; `--yes` confirms installation. |
| `export-pack`, `import-pack` | Export or preview importing a shareable JSON pack. |
| `list`, `conflicts`, `search` | Browse the installed library and its file conflicts. |
| `backup`, `restore`, `launch`, `playtime` | Back up or restore game data, launch NWN, and view playtime. |
| `adopt`, `snapshot`, `restore-original`, `changed`, `unmanaged`, `cleanup` | Track existing files and preview or move unmanaged files to trash. |
| `profile-save`, `profile-apply`, `group` | Save and apply profiles or manage mod groups. |
| `note`, `rate`, `meta` | View or edit mod metadata. |
| `saves`, `chars`, `portraits` | Manage save sets or browse characters and portraits. |
| `startscreen`, `splash` | View or change the game start screen and app splash screen. |
| `workshop list`, `workshop import` | List or import Steam Workshop items. |
| `convert-bik` | Convert BIK movies to WBM with FFmpeg. |
| `export`, `import`, `export-profile`, `import-profile` | Export or import mods and profiles. |
| `alias`, `extmap` | Manage folder aliases or view and reset the extension map. |

## contributing and security

See [CONTRIBUTING.md](CONTRIBUTING.md) for development and test instructions. Report security issues using the process in [SECURITY.md](SECURITY.md).

## credits

The Neverwinter Vault provides the project catalog and images shown in the Vault tab. 7-Zip ([https://www.7-zip.org/](https://www.7-zip.org/)) is used for archive extraction; optional external tools include `unrar` for RAR archives and FFmpeg for BIK-to-WBM conversion. These tools keep their own licenses. See [THIRD_PARTY_LICENSES](THIRD_PARTY_LICENSES) for third-party license information.

NITREWRITTEN was made by ada_dev. Run `nwnmods about` to see the application version and credits.

## license

NITREWRITTEN is licensed under the [MIT License](LICENSE). Licenses for third-party tools and libraries, including 7-Zip, remain in effect; see [THIRD_PARTY_LICENSES](THIRD_PARTY_LICENSES).
