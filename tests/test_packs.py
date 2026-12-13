import importlib
import json

import pytest

import nwnmods
from nwnmods import Err
from nwnmods import packs as packs_module
from nwnmods import config as config_module

cli_module = importlib.import_module("nwnmods.cli")


VAULT = "https://neverwintervault.org"


def project_url(slug):
    return f"{VAULT}/project/nwnee/mods/{slug}"


def mod_record(url, enabled=True, version="1.0"):
    return {"enabled": enabled, "vault_url": url, "source": url, "version": version,
            "files": ["hak/local-copy.hak"], "notes": "private note", "author": "private author"}


def valid_pack():
    url_a, url_b = project_url("a"), project_url("b")
    return {
        "schema_version": 1,
        "name": "Campaign",
        "mods": [{"url": url_a, "name": "A", "version": "1.0"},
                 {"url": url_b, "name": "B", "version": "2.0"}],
        "group_order": ["Core"],
        "groups": [{"name": "Core", "mods": [url_a, url_b]}],
        "profiles": [{"name": "Default", "mods": [url_b, url_a]}],
    }


def simple_plan(url):
    node = {"key": url, "name": "A", "kind": "vault", "url": url, "source": "",
            "download_url": f"{VAULT}/files/a.zip", "file_name": "a.zip", "confidence": "exact",
            "installed": False, "enabled": False, "root": True, "dependencies": [], "requires": []}
    return {"root": url, "items": [node], "items_by_key": {url: node}, "order": [url],
            "unresolved": [], "ready": True}


def test_pack_export_roundtrip_contains_only_vault_references_and_order(tmp_path):
    lib = nwnmods.Library(tmp_path / "user")
    lib.mods.update({"A": mod_record(project_url("a")), "B": mod_record(project_url("b")),
                     "Local": mod_record("", enabled=True)})
    lib.mods["Local"]["source"] = "local-path"
    lib.d["groups"] = {"Core": ["A", "B"], "Unused": ["Local"]}
    lib.d["profiles"] = {"Default": ["B", "A", "Local"]}

    pack = packs_module.export_pack(lib, "Campaign")
    roundtrip = packs_module.validate_pack(json.loads(packs_module.serialize_pack(pack)))

    assert [item["url"] for item in roundtrip["mods"]] == [project_url("a"), project_url("b")]
    assert roundtrip["group_order"] == ["Core", "Unused"]
    assert roundtrip["groups"][0]["mods"] == [project_url("a"), project_url("b")]
    assert roundtrip["profiles"][0]["mods"] == [project_url("b"), project_url("a")]
    serialized = packs_module.serialize_pack(pack)
    assert "private note" not in serialized
    assert "private author" not in serialized
    assert "local-path" not in serialized
    assert '"files":' not in serialized


@pytest.mark.parametrize("mutate", [
    lambda pack: pack.update(schema_version=2),
    lambda pack: pack.update(extra="private"),
    lambda pack: pack["mods"][0].update(path="C:/game/hak/a.hak"),
    lambda pack: pack["mods"][0].update(url="http://neverwintervault.org/project/nwnee/mods/a"),
    lambda pack: pack["mods"][0].update(url="https://evil.example/project/nwnee/mods/a"),
])
def test_pack_import_rejects_unsupported_schema_personal_or_unsafe_urls(mutate):
    pack = valid_pack()
    mutate(pack)

    with pytest.raises(Err):
        packs_module.validate_pack(pack)


def test_import_pack_plan_marks_existing_projects_and_preserves_layout(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    lib.mods["Existing A"] = mod_record(project_url("a"))
    pack = valid_pack()
    first_plan = {"root": "mod:Existing A", "items": [
        {"key": "mod:Existing A", "name": "Existing A", "kind": "installed", "url": project_url("a"),
         "installed": True, "enabled": True, "dependencies": []}],
        "items_by_key": {"mod:Existing A": {"key": "mod:Existing A", "name": "Existing A", "kind": "installed",
                                             "url": project_url("a"), "installed": True, "enabled": True,
                                             "dependencies": []}},
        "order": [], "unresolved": [], "ready": True}
    second_node = {"key": project_url("b"), "name": "B", "kind": "vault", "url": project_url("b"),
                   "installed": False, "enabled": False, "dependencies": [], "download_url": f"{VAULT}/files/b.zip"}
    second_plan = {"root": project_url("b"), "items": [second_node], "items_by_key": {project_url("b"): second_node},
                   "order": [project_url("b")], "unresolved": [], "ready": True}
    monkeypatch.setattr(packs_module, "plan_install", lambda _lib, url, **_kw:
                        first_plan if url == project_url("a") else second_plan)

    plan = packs_module.plan_import_pack(lib, pack)

    assert plan["ready"] is True
    assert [item["installed_name"] for item in plan["already_installed"]] == ["Existing A"]
    assert plan["order"] == [project_url("b")]
    assert plan["group_order"] == ["Core"]
    assert plan["groups"][0]["mods"] == [project_url("a"), project_url("b")]


def test_execute_pack_import_installs_only_after_confirmed_plan_and_maps_layout(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    lib.mods["Existing A"] = mod_record(project_url("a"))
    pack = valid_pack()
    new_node = {"key": project_url("b"), "name": "B", "kind": "vault", "url": project_url("b"),
                "installed": False, "enabled": False, "dependencies": [], "download_url": f"{VAULT}/files/b.zip"}
    subplan = {"root": project_url("b"), "items": [new_node], "items_by_key": {project_url("b"): new_node},
               "order": [project_url("b")], "unresolved": [], "ready": True}
    monkeypatch.setattr(packs_module, "plan_install", lambda *_args, **_kwargs: subplan)
    executions = []

    def fake_execute(_plan):
        executions.append(True)
        lib.mods["B"] = mod_record(project_url("b"))
        return ["B"]

    monkeypatch.setattr(lib, "execute_install_plan", fake_execute)
    plan = packs_module.plan_import_pack(lib, pack)

    result = packs_module.execute_pack_import(lib, plan)

    assert executions == [True]
    assert result["installed"] == ["B"]
    assert lib.groups()["Core"] == ["Existing A", "B"]
    assert lib.d["profiles"]["Default"] == ["B", "Existing A"]


def test_pack_export_rejects_active_mod_without_vault_url(tmp_path):
    lib = nwnmods.Library(tmp_path / "user")
    lib.mods["Local"] = mod_record("")

    with pytest.raises(Err, match="Vault-linked"):
        packs_module.export_pack(lib, "Local pack")


def test_cli_export_pack_prints_shareable_json_without_local_paths(tmp_path, monkeypatch, capsys):
    user_dir = tmp_path / "user"
    lib = nwnmods.Library(user_dir)
    lib.mods["A"] = mod_record(project_url("a"))
    lib.save()
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")

    nwnmods.cli(["--user", str(user_dir), "export-pack", "Campaign"])

    output = capsys.readouterr().out
    pack = json.loads(output)
    assert pack["name"] == "Campaign"
    assert "local-copy.hak" not in output
    assert str(user_dir) not in output


def test_cli_import_pack_previews_without_installing(tmp_path, monkeypatch, capsys):
    user_dir = tmp_path / "user"
    pack_file = tmp_path / "campaign.json"
    pack_file.write_text(packs_module.serialize_pack(valid_pack()), encoding="utf-8")
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")
    monkeypatch.setattr(packs_module, "plan_install", lambda _lib, url, **_kwargs: simple_plan(url))
    monkeypatch.setattr(packs_module, "execute_pack_import",
                        lambda *_args, **_kwargs: pytest.fail("preview must not install"))

    nwnmods.cli(["--user", str(user_dir), "import-pack", str(pack_file)])

    assert "Preview only" in capsys.readouterr().out
    assert nwnmods.Library(user_dir).mods == {}


def test_cli_import_pack_executes_only_with_yes(tmp_path, monkeypatch, capsys):
    user_dir = tmp_path / "user"
    pack_file = tmp_path / "campaign.json"
    pack_file.write_text(packs_module.serialize_pack(valid_pack()), encoding="utf-8")
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")
    monkeypatch.setattr(packs_module, "plan_install", lambda _lib, url, **_kwargs: simple_plan(url))
    monkeypatch.setattr(cli_module, "execute_pack_import",
                        lambda _lib, _plan: {"pack": "Campaign", "installed": ["A", "B"]})

    nwnmods.cli(["--user", str(user_dir), "import-pack", str(pack_file), "--yes"])

    assert "[OK] imported pack Campaign" in capsys.readouterr().out


def test_write_pack_refuses_to_overwrite_an_existing_file(tmp_path):
    path = tmp_path / "campaign.json"
    path.write_text("keep", encoding="utf-8")

    with pytest.raises(Err, match="Refusing to overwrite"):
        packs_module.write_pack(valid_pack(), path)

    assert path.read_text(encoding="utf-8") == "keep"