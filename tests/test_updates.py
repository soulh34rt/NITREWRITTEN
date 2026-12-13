import zipfile
import importlib
from pathlib import Path

import pytest

import nwnmods
from nwnmods import Err
from nwnmods import updates as updates_module
from nwnmods import vault as vault_module
from nwnmods import config as config_module

cli_module = importlib.import_module("nwnmods.cli")


VAULT = "https://neverwintervault.org"


def project_url(slug):
    return f"{VAULT}/project/nwnee/mods/{slug}"


def package(path, hak_name, content):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"hak/{hak_name}.hak", content)
    return path


def add_mod(lib, name, url="", installed="2026-01-01T12:00:00", requires=None):
    lib.mods[name] = {"files": [], "stash": {}, "enabled": True, "date": installed,
                      "source": url, "vault_url": url, "requires": requires or [],
                      "dependents": [], "author": "", "version": ""}


def test_check_updates_returns_only_projects_updated_after_install(tmp_path):
    lib = nwnmods.Library(tmp_path / "user")
    url = project_url("newer")
    add_mod(lib, "Newer", url)
    catalog = [{"url": url, "title": "Newer", "updated": "2026-01-02T00:00:00"}]

    updates = updates_module.check_updates(lib, catalog)

    assert len(updates) == 1
    assert updates[0]["name"] == "Newer"
    assert updates[0]["updated"] == "2026-01-02T00:00:00"


def test_check_updates_ignores_unchanged_or_older_projects(tmp_path):
    lib = nwnmods.Library(tmp_path / "user")
    url = project_url("same")
    add_mod(lib, "Same", url)

    assert updates_module.check_updates(lib, [{"url": url, "updated": "2026-01-01T12:00:00"}]) == []
    assert updates_module.check_updates(lib, [{"url": url, "updated": "2025-12-31T12:00:00"}]) == []


@pytest.mark.parametrize("record", [
    {"vault_url": project_url("no-installed-date"), "date": ""},
    {"vault_url": project_url("no-installed-date"), "date": "not a date"},
])
def test_check_updates_skips_missing_or_unparseable_install_date(tmp_path, record):
    lib = nwnmods.Library(tmp_path / "user")
    lib.mods["Unknown Date"] = {**record, "files": [], "stash": {}, "enabled": True, "requires": []}

    updates = updates_module.check_updates(
        lib, [{"url": project_url("no-installed-date"), "updated": "2026-12-01T00:00:00"}])

    assert updates == []


def test_check_updates_skips_mod_without_vault_project_url(tmp_path):
    lib = nwnmods.Library(tmp_path / "user")
    add_mod(lib, "Local Only", "")

    assert updates_module.check_updates(lib, [{"url": project_url("unrelated"), "updated": "2026-12-01"}]) == []


def test_check_updates_uses_legacy_source_url_when_vault_url_is_missing(tmp_path):
    lib = nwnmods.Library(tmp_path / "user")
    url = project_url("legacy")
    add_mod(lib, "Legacy", url)
    del lib.mods["Legacy"]["vault_url"]

    updates = updates_module.check_updates(lib, [{"url": url, "updated": "2026-02-01T00:00:00"}])

    assert [item["name"] for item in updates] == ["Legacy"]


def test_catalog_normalizes_precise_relative_updated_value():
    html = '''<table><tr><td><a href="/project/nwnee/mods/recent">Recent</a></td>
      <td>Author</td><td>description</td><td>2026-01-01</td><td>20 hours 37 min ago</td><td>5</td></tr></table>'''

    rows, _next_url = vault_module.parse_catalog(html, VAULT)

    assert rows[0]["updated_raw"] == "20 hours 37 min ago"
    assert rows[0]["updated"]
    assert updates_module.parse_update_date(rows[0]["updated"])


def test_catalog_leaves_ambiguous_relative_updated_value_empty():
    html = '''<table><tr><td><a href="/project/nwnee/mods/old">Old</a></td>
      <td>Author</td><td>description</td><td>2020-01-01</td><td>2 months ago</td><td>5</td></tr></table>'''

    rows, _next_url = vault_module.parse_catalog(html, VAULT)

    assert rows[0]["updated"] == ""
    assert rows[0]["updated_raw"] == "2 months ago"


def test_update_preview_does_not_remove_or_download_mod(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    url = project_url("mod")
    package(lib.user / "old.zip", "old", b"old")
    lib.install(lib.user / "old.zip", "Mod", source=url, vault_url=url)
    lib.mods["Mod"]["date"] = "2026-01-01T12:00:00"
    lib.save()
    details = {"url": url, "title": "Mod", "fields": {"Author": "Author"},
               "files": [{"url": f"{VAULT}/files/project/123/files/new.zip", "name": "new.zip"}]}
    monkeypatch.setattr(updates_module, "cached_project_info", lambda _url: details)
    monkeypatch.setattr(updates_module, "vault_project_info",
                        lambda _url: pytest.fail("cached project details should be reused"))
    monkeypatch.setattr(updates_module, "vault_download",
                        lambda *_args, **_kwargs: pytest.fail("preview must not download"))
    update = {"name": "Mod", "url": url, "updated": "2026-02-01T00:00:00"}

    plan = updates_module.update_plan(lib, "Mod", update)

    assert plan["ready"] is True
    assert plan["file"]["url"].endswith("new.zip")
    assert lib.mods["Mod"]["vault_url"] == url
    assert (lib.user / "hak" / "old.hak").read_bytes() == b"old"


def test_execute_update_backs_up_previous_version_in_trash(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    url = project_url("mod")
    old_package = package(lib.user / "old.zip", "old", b"old")
    lib.install(old_package, "Mod", source=url, vault_url=url, requires=["Base"])
    lib.mods["Mod"]["date"] = "2026-01-01T12:00:00"
    lib.save()
    details = {"url": url, "title": "Mod", "fields": {"Author": "Vault Author", "Version": "2"},
               "files": [{"url": f"{VAULT}/files/project/123/files/new.zip", "name": "new.zip"}]}
    monkeypatch.setattr(updates_module, "cached_project_info", lambda _url: details)
    monkeypatch.setattr(updates_module, "vault_download",
                        lambda _url, dest, _referer, _fallback: package(Path(dest) / "new.zip", "new", b"new"))
    update = {"name": "Mod", "url": url, "updated": "2026-02-01T00:00:00"}
    plan = updates_module.update_plan(lib, "Mod", update)

    result = updates_module.execute_update(lib, "Mod", plan)

    assert result["name"] == "Mod"
    assert (lib.user / "hak" / "new.hak").read_bytes() == b"new"
    assert lib.mods["Mod"]["requires"] == ["Base"]
    assert lib.mods["Mod"]["vault_url"] == url
    assert lib.mods["Mod"]["author"] == "Vault Author"
    assert lib.mods["Mod"]["version"] == "2"
    assert list((lib.base / "trash").rglob("old.hak"))


def test_update_plan_requires_file_choice_when_project_has_multiple_downloads(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    url = project_url("multi")
    add_mod(lib, "Multi", url)
    details = {"url": url, "title": "Multi", "fields": {}, "files": [
        {"url": f"{VAULT}/files/project/123/files/one.zip", "name": "one.zip"},
        {"url": f"{VAULT}/files/project/123/files/two.zip", "name": "two.zip"},
    ]}
    monkeypatch.setattr(updates_module, "cached_project_info", lambda _url: details)
    update = {"name": "Multi", "url": url, "updated": "2026-02-01T00:00:00"}

    plan = updates_module.update_plan(lib, "Multi", update)

    assert plan["ready"] is False
    assert "select" in plan["reason"].lower()


def test_update_plan_rejects_stale_or_older_update_dates(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    url = project_url("stale")
    add_mod(lib, "Stale", url)
    monkeypatch.setattr(updates_module, "cached_project_info", lambda _url: {
        "url": url, "title": "Stale", "fields": {},
        "files": [{"url": f"{VAULT}/files/project/123/files/update.zip", "name": "update.zip"}],
    })

    with pytest.raises(Err, match="not newer"):
        updates_module.update_plan(lib, "Stale", {"url": url, "updated": "2026-01-01T12:00:00"})


def test_gui_exposes_update_indicator_and_confirmation_button():
    source = (Path(nwnmods.__file__).parent / "gui.py").read_text(encoding="utf-8")

    assert 'text="Check Updates", command=self.check_updates_ui' in source
    assert 'text="Update Selected", command=self.update_selected_ui' in source
    assert "def check_updates_ui(self):" in source
    assert "def update_selected_ui(self):" in source
    assert "self.lib.execute_update" in source


def test_cli_updates_lists_only_and_reports_available_updates(tmp_path, monkeypatch, capsys):
    update = {"name": "Mod", "url": project_url("mod"), "installed_at": "2026-01-01T12:00:00",
              "updated": "2026-02-01T00:00:00"}
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")
    monkeypatch.setattr(cli_module.Library, "check_updates", lambda _self: updates_module.UpdateList([update]))

    nwnmods.cli(["--user", str(tmp_path / "user"), "updates"])

    assert "Mod: installed 2026-01-01T12:00:00; Vault updated 2026-02-01T00:00:00" in capsys.readouterr().out


def test_cli_update_previews_without_executing_by_default(tmp_path, monkeypatch, capsys):
    plan = {"ready": True, "name": "Mod", "updated": "2026-02-01T00:00:00",
            "file": {"name": "new.zip", "url": f"{VAULT}/files/project/123/files/new.zip"}}
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")
    monkeypatch.setattr(cli_module.Library, "update_plan", lambda _self, _name, file_url=None: plan)
    monkeypatch.setattr(cli_module.Library, "execute_update",
                        lambda *_args, **_kwargs: pytest.fail("preview must not execute"))

    nwnmods.cli(["--user", str(tmp_path / "user"), "update", "Mod"])

    assert "Preview only" in capsys.readouterr().out


def test_cli_update_executes_only_with_yes(tmp_path, monkeypatch, capsys):
    plan = {"ready": True, "name": "Mod", "updated": "2026-02-01T00:00:00",
            "file": {"name": "new.zip", "url": f"{VAULT}/files/project/123/files/new.zip"}}
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")
    monkeypatch.setattr(cli_module.Library, "update_plan", lambda _self, _name, file_url=None: plan)
    monkeypatch.setattr(cli_module.Library, "execute_update",
                        lambda _self, name, _plan, **_kwargs: {"name": name, "backup_dir": "trash"})

    nwnmods.cli(["--user", str(tmp_path / "user"), "update", "Mod", "--yes"])

    assert "[OK] updated Mod" in capsys.readouterr().out