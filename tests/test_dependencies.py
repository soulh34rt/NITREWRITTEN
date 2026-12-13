import json
import zipfile
from datetime import datetime
from pathlib import Path

from urllib.request import Request

import pytest

import nwnmods
from nwnmods import Err, config as config_module
from nwnmods import dependencies as deps_module
from nwnmods import library as library_module
from nwnmods import vault as vault_module


VAULT = "https://neverwintervault.org"


def project_url(slug):
    return f"{VAULT}/project/nwnee/mods/{slug}"


def file_url(slug):
    return f"{VAULT}/files/project/123/files/{slug}.zip"


def project_item(slug, title):
    return {"title": title, "url": project_url(slug), "game": "nwnee", "cat": "Modules",
            "author": "", "desc": "", "posted": "2026-01-01", "votes": 0}


def project_info(slug, title, requirements="", links=(), files=None):
    return {"title": title, "url": project_url(slug), "desc": "", "fields": {"Requirements": requirements},
            "project_links": [{"url": url, "title": label} for url, label in links],
            "files": files if files is not None else [{"url": file_url(slug), "name": f"{slug}.zip"}],
            "image": None, "images": []}


def install_package(path, filename):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"hak/{filename}.hak", filename.encode("ascii"))
    return path


def configure_vault(monkeypatch, items, details):
    monkeypatch.setattr(deps_module, "cached_vault_catalog", lambda: list(items))
    monkeypatch.setattr(deps_module, "cached_project_info", lambda url: details.get(url))
    monkeypatch.setattr(deps_module, "vault_project_info", lambda url: details[url])


def test_parse_project_collects_only_vault_project_links_from_description():
    html = '''<div class="field field-name-body field-type-text-with-summary">
      Needs <a href="/project/nwnee/hak/cep">CEP hak</a>.
      <a href="https://example.test/project/nwnee/mods/other">outside link</a>
    </div><div class="related"><a href="/project/nwnee/mods/related">not description</a></div>'''

    info = vault_module.parse_project(html, project_url("root"))

    assert info["project_links"] == [{"url": f"{VAULT}/project/nwnee/hak/cep", "title": "CEP hak"}]


def test_parse_project_rejects_excessive_dependency_links(monkeypatch):
    monkeypatch.setattr(vault_module, "MAX_PROJECT_LINKS", 1)
    html = '''<div class="field-name-body"><a href="/project/nwnee/mods/a">A</a>
      <a href="/project/nwnee/mods/b">B</a></div>'''

    with pytest.raises(Err, match="too many project links"):
        vault_module.parse_project(html, project_url("root"))


def test_parse_project_rejects_excessive_download_file_count(monkeypatch):
    monkeypatch.setattr(vault_module, "MAX_PROJECT_FILES", 1)
    html = '''<a href="/files/project/123/files/a.zip">A</a>
      <a href="/files/project/123/files/b.zip">B</a>'''

    with pytest.raises(Err, match="too many downloadable files"):
        vault_module.parse_project(html, project_url("root"))


def test_parse_catalog_rejects_oversized_numeric_fields():
    votes = "9" * 5000
    html = (f'<table><tr><td><a href="/project/nwnee/mods/project">Project</a></td>'
            f'<td>Author</td><td>Description</td><td>2026-01-01</td><td>2026-01-02</td><td>{votes}</td></tr></table>')

    with pytest.raises(Err, match="too many or oversized"):
        vault_module.parse_catalog(html, VAULT)


@pytest.mark.parametrize("url", [
    "http://neverwintervault.org/project/nwnee/mods/a",
    "https://evil.example/project/nwnee/mods/a",
    "https://neverwintervault.org.evil.example/project/nwnee/mods/a",
    "https://user@neverwintervault.org/project/nwnee/mods/a",
])
def test_vault_project_fetch_rejects_non_vault_urls(url):
    with pytest.raises(Err, match="HTTPS.*Neverwinter Vault"):
        vault_module.vault_project_info(url)


def test_vault_redirect_handler_rejects_external_host():
    handler = vault_module._VaultRedirectHandler()

    with pytest.raises(Err, match="redirect.*left"):
        handler.redirect_request(Request(project_url("root")), None, 302, "Found", {},
                                "https://evil.example/project/nwnee/mods/root")


def test_vault_image_fetch_uses_cache_and_only_requests_vault_urls(monkeypatch):
    requested = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, size):
            return b"image-data"

    class Opener:
        def open(self, request, timeout):
            requested.append((request.full_url, timeout))
            return Response()

    monkeypatch.setattr(vault_module, "vault_cache_get", lambda _url: None)
    monkeypatch.setattr(vault_module, "vault_cache_put", lambda url, data: requested.append((url, data)))
    monkeypatch.setattr(vault_module.urllib.request, "build_opener", lambda *_handlers: Opener())
    monkeypatch.setattr(vault_module.time, "sleep", lambda _seconds: None)

    image_url = f"{VAULT}/files/project/123/images/cover.jpg"
    assert vault_module.vault_fetch_bytes(image_url) == b"image-data"
    assert requested[0] == (image_url, 40)
    assert requested[1] == (image_url, b"image-data")


def test_vault_image_fetch_rejects_external_url_before_cache_access(monkeypatch):
    monkeypatch.setattr(vault_module, "vault_cache_get",
                        lambda _url: pytest.fail("external URLs must be rejected before cache lookup"))

    with pytest.raises(Err, match="HTTPS.*Neverwinter Vault"):
        vault_module.vault_fetch_bytes("https://example.test/cover.jpg")


def test_vault_http_get_rejects_unbounded_response_limit_before_network(monkeypatch):
    monkeypatch.setattr(vault_module.urllib.request, "build_opener",
                        lambda *_args: pytest.fail("invalid limits must fail before network access"))

    with pytest.raises(Err, match="response size limit"):
        vault_module.http_get(project_url("root"), max_bytes=vault_module.MAX_VAULT_PAGE_BYTES + 1)


def test_vault_http_get_serializes_requests_with_minimum_pause(monkeypatch):
    sleeps = []
    clock = [10.0]

    class Response:
        headers = type("Headers", (), {"get_content_charset": lambda _self: "utf-8"})()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, _size):
            return b"ok"

    class Opener:
        def open(self, _request, timeout):
            assert timeout == 40
            return Response()

    monkeypatch.setattr(vault_module, "_LAST_VAULT_REQUEST", 0.0)
    monkeypatch.setattr(vault_module.time, "monotonic", lambda: clock[0])

    def fake_sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(vault_module.time, "sleep", fake_sleep)
    monkeypatch.setattr(vault_module.urllib.request, "build_opener", lambda *_handlers: Opener())
    vault_module.http_get(project_url("first"))
    vault_module.http_get(project_url("second"))

    assert sleeps == [pytest.approx(0.3)]


def test_vault_download_retains_partial_file_on_size_limit(tmp_path, monkeypatch):
    class Response:
        headers = {"Content-Type": "application/zip"}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def geturl(self):
            return file_url("package")

        def read(self, _size):
            return b"too large"

    class Opener:
        def open(self, _request, timeout):
            assert timeout == 90
            return Response()

    monkeypatch.setattr(vault_module.urllib.request, "build_opener", lambda *_handlers: Opener())
    monkeypatch.setattr(vault_module.time, "sleep", lambda _seconds: None)
    destination = tmp_path / ".nwnmods" / "trash" / "download"

    with pytest.raises(Err, match="partial data remains"):
        vault_module.vault_download(file_url("package"), destination, max_bytes=2)

    partials = list(destination.glob("*.part"))
    assert len(partials) == 1
    assert partials[0].exists()


def test_vault_project_info_is_cached_and_does_not_repeat_http_get(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")
    calls = []
    html = '<title>Cached Project | Neverwinter Vault</title><div class="field-name-body">A description.</div>'

    def fake_http_get(url):
        calls.append(url)
        return html

    monkeypatch.setattr(vault_module, "http_get", fake_http_get)
    url = project_url("cached")

    first = vault_module.vault_project_info(url)
    second = vault_module.vault_project_info(url)

    assert first == second
    assert calls == [url]


def test_plan_install_builds_dependency_chain_in_postorder(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    root = project_info("root", "Root", links=[(project_url("dep-a"), "Dep A")])
    dep_a = project_info("dep-a", "Dep A", requirements="Dep B")
    dep_b = project_info("dep-b", "Dep B")
    items = [project_item("root", "Root"), project_item("dep-a", "Dep A"), project_item("dep-b", "Dep B")]
    details = {info["url"]: info for info in (root, dep_a, dep_b)}
    configure_vault(monkeypatch, items, details)

    plan = deps_module.plan_install(lib, project_url("root"), root_name="Root", root_file_url=file_url("root"))

    nodes = {item["key"]: item for item in plan["items"]}
    assert [nodes[key]["name"] for key in plan["order"]] == ["Dep B", "Dep A", "Root"]
    assert plan["unresolved"] == []
    assert plan["ready"] is True


def test_plan_install_detects_project_link_cycle(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    root = project_info("root", "Root", links=[(project_url("dep"), "Dep")])
    dep = project_info("dep", "Dep", links=[(project_url("root"), "Root")])
    configure_vault(monkeypatch, [project_item("dep", "Dep")],
                    {root["url"]: root, dep["url"]: dep})

    plan = deps_module.plan_install(lib, root["url"], root_name="Root", root_file_url=file_url("root"))

    assert any("cycle" in issue["reason"].lower() for issue in plan["unresolved"])
    assert plan["ready"] is False


def test_plan_install_skips_already_installed_declared_dependency(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    lib.mods["Root"] = {"requires": ["Dep"], "files": [], "stash": {}, "enabled": True,
                        "vault_url": "", "source": "", "date": "2026-01-01"}
    lib.mods["Dep"] = {"requires": [], "files": [], "stash": {}, "enabled": True,
                       "vault_url": "", "source": "", "date": "2026-01-01"}
    monkeypatch.setattr(deps_module, "cached_vault_catalog", lambda: [])

    plan = deps_module.plan_install(lib, "Root")

    assert plan["order"] == []
    assert {item["name"]: item["installed"] for item in plan["items"]} == {"Root": True, "Dep": True}


def test_plan_install_does_not_choose_ambiguous_vault_candidate(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    root = project_info("root", "Root", requirements="Dependency")
    first = project_info("dep-a", "Dependency")
    second = project_info("dep-b", "Dependency")
    items = [project_item("dep-a", "Dependency"), project_item("dep-b", "Dependency")]
    configure_vault(monkeypatch, items, {info["url"]: info for info in (root, first, second)})

    plan = deps_module.plan_install(lib, root["url"], root_name="Root", root_file_url=file_url("root"))

    issue = next(issue for issue in plan["unresolved"] if issue["name"] == "Dependency")
    assert issue["reason"] == "ambiguous candidate"
    assert len(issue["candidates"]) == 2
    assert plan["ready"] is False


def test_plan_install_maps_missing_hak_by_cached_project_file_name(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    module = tmp_path / "module.mod"
    module.write_bytes(b"synthetic")
    monkeypatch.setattr(deps_module, "inspect_module",
                        lambda _path: {"name": "Module", "haks": ["needed"], "custom_tlk": None})
    root_info = project_info("root", "Root")
    candidate_info = project_info("asset", "Unrelated Pack", files=[
        {"url": file_url("asset"), "name": "needed.hak"},
    ])
    items = [project_item("asset", "Unrelated Pack")]
    configure_vault(monkeypatch, items, {root_info["url"]: root_info, candidate_info["url"]: candidate_info})

    plan = deps_module.plan_install(lib, module, root_name="Module")

    assert [plan["items_by_key"][key]["name"] for key in plan["order"]] == ["Unrelated Pack", "Module"]
    assert plan["items_by_key"][project_url("asset")]["confidence"] == "exact"


def test_plan_install_stops_at_maximum_dependency_depth(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    items, details = [], {}
    for index in range(7):
        slug = f"dep-{index}"
        links = [(project_url(f"dep-{index + 1}"), f"Dep {index + 1}")] if index < 6 else []
        info = project_info(slug, f"Dep {index}", links=links)
        details[info["url"]] = info
        items.append(project_item(slug, f"Dep {index}"))
    root = project_info("root", "Root", links=[(project_url("dep-0"), "Dep 0")])
    details[root["url"]] = root
    configure_vault(monkeypatch, items, details)

    plan = deps_module.plan_install(lib, root["url"], root_name="Root", root_file_url=file_url("root"), max_depth=5)

    assert any("depth" in issue["reason"].lower() for issue in plan["unresolved"])
    assert plan["ready"] is False


def test_execute_plan_rolls_back_prior_installs_to_trash_on_later_failure(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    root = project_info("root", "Root", links=[(project_url("dep-a"), "Dep A")])
    dep_a = project_info("dep-a", "Dep A", links=[(project_url("dep-b"), "Dep B")])
    dep_b = project_info("dep-b", "Dep B")
    items = [project_item("dep-a", "Dep A"), project_item("dep-b", "Dep B")]
    configure_vault(monkeypatch, items, {info["url"]: info for info in (root, dep_a, dep_b)})
    plan = deps_module.plan_install(lib, root["url"], root_name="Root", root_file_url=file_url("root"))
    downloads = []

    def fake_download(url, dest_dir, referer=None, fallback=None):
        downloads.append(url)
        if url == file_url("dep-a"):
            raise Err("simulated download failure")
        return install_package(Path(dest_dir) / (fallback or "dep.zip"), "dep-b")

    monkeypatch.setattr(deps_module, "vault_download", fake_download)

    with pytest.raises(Err, match="simulated download failure"):
        deps_module.execute_plan(lib, plan)

    assert downloads == [file_url("dep-b"), file_url("dep-a")]
    assert lib.mods == {}
    assert not (lib.user / "hak" / "dep-b.hak").exists()
    trash = list((lib.base / "trash").rglob("dep-b.hak"))
    assert trash


def test_execute_plan_registers_requires_and_vault_provenance(tmp_path, monkeypatch):
    lib = nwnmods.Library(tmp_path / "user")
    root = project_info("root", "Root", links=[(project_url("dep-a"), "Dep A")])
    dep_a = project_info("dep-a", "Dep A", links=[(project_url("dep-b"), "Dep B")])
    dep_b = project_info("dep-b", "Dep B")
    details = {info["url"]: info for info in (root, dep_a, dep_b)}
    configure_vault(monkeypatch, [project_item("dep-a", "Dep A"), project_item("dep-b", "Dep B")], details)
    plan = deps_module.plan_install(lib, root["url"], root_name="Root", root_file_url=file_url("root"))

    def fake_download(url, dest_dir, referer=None, fallback=None):
        return install_package(Path(dest_dir) / fallback, Path(fallback).stem)

    monkeypatch.setattr(deps_module, "vault_download", fake_download)

    deps_module.execute_plan(lib, plan)

    assert lib.mods["Dep A"]["requires"] == ["Dep B"]
    assert lib.mods["Dep A"]["vault_url"] == project_url("dep-a")
    assert lib.mods["Dep B"]["vault_url"] == project_url("dep-b")
    assert lib.mods["Root"]["requires"] == ["Dep A"]
    assert lib.mods["Root"]["vault_url"] == root["url"]


def test_cli_install_with_deps_previews_without_installing(tmp_path, monkeypatch, capsys):
    user_dir = tmp_path / "user"
    package = install_package(tmp_path / "bundle.zip", "bundle")
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")

    nwnmods.cli(["--user", str(user_dir), "install", str(package), "--with-deps"])

    assert "Preview only" in capsys.readouterr().out
    assert nwnmods.Library(user_dir).mods == {}


def test_cli_install_with_deps_yes_installs_after_confirmation_flag(tmp_path, monkeypatch, capsys):
    user_dir = tmp_path / "user"
    package = install_package(tmp_path / "bundle.zip", "bundle")
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")

    nwnmods.cli(["--user", str(user_dir), "install", str(package), "--with-deps", "--yes"])

    lib = nwnmods.Library(user_dir)
    assert "bundle" in lib.mods
    assert lib.mods["bundle"]["requires"] == []
    assert "installed dependency plan" in capsys.readouterr().out


def test_library_install_records_vault_url_requires_and_provenance(tmp_path):
    package = install_package(tmp_path / "vault-mod.zip", "from-vault")
    lib = nwnmods.Library(tmp_path / "user")

    lib.install(package, "From Vault", source=project_url("from-vault"), requires=["Base Hak"],
                author="Vault Author", version="1.2")

    record = lib.mods["From Vault"]
    assert record["vault_url"] == project_url("from-vault")
    assert record["source"] == project_url("from-vault")
    assert record["requires"] == ["Base Hak"]
    assert record["author"] == "Vault Author"
    assert record["version"] == "1.2"
    assert record["date"]


def test_library_remove_uses_unique_trash_path_and_preserves_existing_trash(tmp_path, monkeypatch):
    class FixedDateTime:
        @staticmethod
        def now():
            return datetime(2026, 1, 1, 0, 0, 0, 123456)

    monkeypatch.setattr(library_module, "datetime", FixedDateTime)
    package = install_package(tmp_path / "safe.zip", "safe")
    lib = nwnmods.Library(tmp_path / "user")
    lib.install(package, "RollbackSafe")
    existing = lib.base / "trash" / "remove-RollbackSafe-20260101-000000-123456-0"
    sentinel = existing / "stash" / "keep.txt"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("keep", encoding="utf-8")

    lib.remove("RollbackSafe")

    assert sentinel.read_text(encoding="utf-8") == "keep"
    recovered = list((lib.base / "trash").rglob("safe.hak"))
    assert recovered and recovered[0].read_bytes() == b"safe"
    assert "RollbackSafe" not in lib.mods


def test_cached_catalog_ignores_unmarked_legacy_data(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")
    (tmp_path / "vault_nwnee.json").write_text(json.dumps([project_item("old", "Old")]), encoding="utf-8")

    assert vault_module.cached_vault_catalog("nwnee") is None


def test_cached_catalog_ignores_complete_cache_without_updated_column(tmp_path, monkeypatch):
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")
    cached = {"complete": True, "items": [project_item("old", "Old")]}
    (tmp_path / "vault_nwnee.json").write_text(json.dumps(cached), encoding="utf-8")

    assert vault_module.cached_vault_catalog("nwnee") is None


def test_gui_dependency_install_flow_uses_checkbox_plan_and_no_automatic_install():
    source = (Path(nwnmods.__file__).parent / "gui.py").read_text(encoding="utf-8")

    assert '"Install with Dependencies...", self.install_with_deps_ui' in source
    assert "def _dependency_plan_dialog(self, plan):" in source
    assert "Nothing will be installed until you confirm." in source
    assert "ttk.Checkbutton(rows" in source
    assert "self.lib.plan_install(it[\"url\"]" in source
    assert 'vault_fetch_bytes(info["image"])' in source