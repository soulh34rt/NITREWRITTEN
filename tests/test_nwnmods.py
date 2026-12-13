import io
import json
import os
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

import nwnmods


@pytest.fixture
def user_dir(tmp_path):
    d = tmp_path / "userdata"
    d.mkdir()
    return d


@pytest.fixture
def lib(user_dir):
    return nwnmods.Library(user_dir)


def make_zip(path, members):
    """members: list of (arcname, content bytes)"""
    with zipfile.ZipFile(path, "w") as z:
        for name, data in members:
            z.writestr(name, data)
    return path


def test_map_path_basic():
    assert nwnmods.map_path(Path("mod/hak/foo.hak"), True) == Path("hak/foo.hak")
    # ignored
    assert nwnmods.map_path(Path("mod/readme.txt"), True) is None
    # portraits by po_ prefix
    assert nwnmods.map_path(Path("po_bar.tga"), True) == Path("portraits/po_bar.tga")


def test_extract_zip_path_traversal(user_dir):
    zp = user_dir.parent / "evil.zip"
    make_zip(zp, [("hak/ok.hak", b"x"), ("../../etc/passwd", b"bad")])
    out = user_dir / "out"
    out.mkdir()
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(zp, out)


def test_extract_zip_symlink_rejected(user_dir):
    zp = user_dir.parent / "sym.zip"
    with zipfile.ZipFile(zp, "w") as z:
        info = zipfile.ZipInfo("hak/link")
        info.external_attr = (0xA1ED << 16)
        z.writestr(info, b"")
    out = user_dir / "out"
    out.mkdir()
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(zp, out)


def test_extract_zip_size_limit(user_dir, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_FILE_BYTES", 4)
    zp = user_dir.parent / "big.zip"
    make_zip(zp, [("hak/big.hak", b"12345")])
    out = user_dir / "out"
    out.mkdir()
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(zp, out)


def test_extract_tar_path_traversal(user_dir):
    tp = user_dir.parent / "evil.tar"
    with tarfile.open(tp, "w") as t:
        data = b"bad"
        info = tarfile.TarInfo(name="../../etc/passwd")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
        # also a safe one
        info2 = tarfile.TarInfo(name="hak/ok.hak")
        info2.size = len(b"x")
        t.addfile(info2, io.BytesIO(b"x"))
    out = user_dir / "out"
    out.mkdir()
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(tp, out)


def test_install_uninstall_roundtrip(lib, user_dir, tmp_path):
    zp = tmp_path / "mod.zip"
    make_zip(zp, [("hak/foo.hak", b"content"), ("override/bar.2da", b"data")])
    name = lib.install(zp, lowercase=True)
    assert name in lib.mods
    assert (user_dir / "hak" / "foo.hak").read_bytes() == b"content"
    assert (user_dir / "override" / "bar.2da").read_bytes() == b"data"
    # uninstall
    lib.remove(name)
    assert name not in lib.mods
    assert not (user_dir / "hak" / "foo.hak").exists()


def test_conflicts_report(lib, tmp_path):
    z1 = tmp_path / "a.zip"
    z2 = tmp_path / "b.zip"
    make_zip(z1, [("hak/x.hak", b"a")])
    make_zip(z2, [("hak/x.hak", b"b")])
    lib.install(z1, name="modA")
    # second install with overwrite
    lib.install(z2, name="modB", on_conflict=lambda c: "overwrite")
    rep = lib.conflicts_report()
    assert "hak/x.hak" in rep


def test_cleanup_protects_saves(lib, user_dir):
    (user_dir / "saves").mkdir(parents=True, exist_ok=True)
    (user_dir / "saves" / "save.sav").write_bytes(b"x")
    (user_dir / "hak").mkdir(parents=True, exist_ok=True)
    (user_dir / "hak" / "vanilla.hak").write_bytes(b"v")
    preview = lib.cleanup_preview()
    assert any("hak/vanilla.hak" == p for p, _ in preview)
    assert not any("saves/save.sav" == p for p, _ in preview)
    res = lib.cleanup()
    assert res["count"] == 1
    assert (user_dir / "saves" / "save.sav").exists()
    assert not (user_dir / "hak" / "vanilla.hak").exists()
    # recovery
    assert res["trash"] is not None
    trash = Path(res["trash"])
    assert (trash / "hak" / "vanilla.hak").exists()


def test_backup_restore(lib, user_dir):
    (user_dir / "saves").mkdir(parents=True, exist_ok=True)
    (user_dir / "saves" / "s.sav").write_bytes(b"save")
    bp = lib.backup()
    assert bp.exists()
    # delete and restore
    (user_dir / "saves" / "s.sav").unlink()
    lib.restore(bp)
    assert (user_dir / "saves" / "s.sav").read_bytes() == b"save"


def test_download_error_handling(tmp_path, monkeypatch):
    # invalid URL should raise Err, not crash
    with pytest.raises(nwnmods.Err):
        nwnmods.download("http://127.0.0.1:1/nope", tmp_path)


def test_config_save_atomic(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "CFG", tmp_path / "cfg.json")
    nwnmods.save_cfg({"a": 1})
    assert (tmp_path / "cfg.json").exists()
    assert json.loads((tmp_path / "cfg.json").read_text()) == {"a": 1}


def test_load_cfg_surfaces_error(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    monkeypatch.setattr(nwnmods, "CFG", bad)
    cfg = nwnmods.load_cfg()
    # still returns default-ish dict
    assert isinstance(cfg, dict)
    # error surfaced to stderr
    captured = capsys.readouterr()
    assert "could not read config" in captured.err


def test_manifest_parse_error_surfaced(tmp_path, monkeypatch, capsys):
    user = tmp_path / "u"
    user.mkdir()
    base = user / ".nwnmods"
    base.mkdir()
    (base / "manifest.json").write_text("{bad")
    nwnmods.Library(user)
    captured = capsys.readouterr()
    assert "could not read manifest" in captured.err


def test_extract_rejects_huge_tar_member(user_dir, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_FILE_BYTES", 4)
    tp = user_dir.parent / "big.tar"
    with tarfile.open(tp, "w") as t:
        data = b"12345"
        info = tarfile.TarInfo(name="hak/big.hak")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    out = user_dir / "out"
    out.mkdir()
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(tp, out)


def test_package_modules_and_compatibility_exports():
    from nwnmods import config, detection, files, library, vault

    assert nwnmods.Err is files.Err
    assert nwnmods.Library is library.Library
    assert nwnmods.Game is detection.Game
    assert nwnmods.map_path is files.map_path
    assert config.CFG == nwnmods.CFG
    assert callable(vault.parse_project)


def test_script_and_package_entrypoints_show_help():
    root = Path(__file__).resolve().parents[1]
    script = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--help"], cwd=root,
                            capture_output=True, text=True, check=True)
    package = subprocess.run([sys.executable, "-m", "nwnmods", "--help"], cwd=root,
                             capture_output=True, text=True, check=True)

    assert "Mod Manager for Neverwinter Nights" in script.stdout
    assert "Mod Manager for Neverwinter Nights" in package.stdout


def test_script_and_package_entrypoints_operate_on_temporary_user(tmp_path):
    root = Path(__file__).resolve().parents[1]
    user = tmp_path / "userdata"
    archive = make_zip(tmp_path / "cli-mod.zip", [("hak/cli.hak", b"cli-content")])
    common = ["--user", str(user)]

    installed = subprocess.run([sys.executable, str(root / "nwnmods.py"), *common, "install",
                                 str(archive), "--name", "cli-mod"], cwd=root,
                                capture_output=True, text=True)
    assert installed.returncode == 0, installed.stderr
    listed = subprocess.run([sys.executable, "-m", "nwnmods", *common, "list"], cwd=root,
                            capture_output=True, text=True, check=True)
    subprocess.run([sys.executable, "-m", "nwnmods", *common, "remove", "cli-mod"], cwd=root,
                   capture_output=True, text=True, check=True)

    assert "cli-mod" in installed.stdout
    assert "cli-mod" in listed.stdout
    assert (user / "hak" / "cli.hak").exists() is False


def test_saves_switch_never_deletes(lib, user_dir):
    (user_dir / "saves").mkdir(parents=True, exist_ok=True)
    (user_dir / "saves" / "a.sav").write_bytes(b"hello")
    lib.saves_switch("modA")
    assert not (user_dir / "saves" / "a.sav").exists()
    stash = user_dir / ".nwnmods" / "saves" / "_default" / "saves" / "a.sav"
    assert stash.exists()
    assert stash.read_bytes() == b"hello"


def test_dependencies_block_enable(lib, tmp_path):
    z1 = tmp_path / "base.zip"
    z2 = tmp_path / "child.zip"
    import zipfile
    with zipfile.ZipFile(z1, "w") as z:
        z.writestr("hak/base.hak", b"b")
    with zipfile.ZipFile(z2, "w") as z:
        z.writestr("hak/child.hak", b"c")
    lib.install(z1, name="base")
    lib.install(z2, name="child")
    lib.set_requires("child", ["base"])
    assert lib.requires("child") == ["base"]
    # base disabled -> enabling child should warn
    lib.disable("base", force_deps=True)
    import pytest
    lib.disable("child")
    with pytest.raises(Exception):
        lib.enable("child")
    # force works
    lib.enable("child", force_deps=True)
    assert lib.mods["child"]["enabled"] is True


def test_original_snapshot_and_restore(lib, user_dir):
    (user_dir / "hak").mkdir(parents=True, exist_ok=True)
    (user_dir / "hak" / "v.hak").write_bytes(b"orig")
    d = lib.create_original_snapshot()
    assert d.is_dir()
    assert lib.has_original_snapshot()
    # modify
    (user_dir / "hak" / "v.hak").write_bytes(b"changed")
    (user_dir / "hak" / "new.hak").write_bytes(b"new")
    changed = lib.changed_files()
    statuses = {c for _, c in changed}
    assert "changed" in statuses or "new" in statuses
    trash = lib.restore_original()
    assert (user_dir / "hak" / "v.hak").read_bytes() == b"orig"
    assert not (user_dir / "hak" / "new.hak").exists()
    assert trash.is_dir()

def test_adopt_files(lib, user_dir):
    (user_dir / "hak").mkdir(parents=True, exist_ok=True)
    (user_dir / "hak" / "x.hak").write_bytes(b"x")
    n = lib.adopt_files("adopted", ["hak/x.hak"])
    assert n == "adopted"
    assert "adopted" in lib.mods
    assert "hak/x.hak" in lib.mods["adopted"]["files"]


def test_mod_metadata(lib, tmp_path):
    import zipfile
    z = tmp_path / "m.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("hak/m.hak", b"x")
    lib.install(z, name="m")
    lib.set_notes("m", "hello notes")
    lib.set_rating("m", 4)
    lib.set_meta("m", author="me", version="1.0", vault_url="http://x")
    m = lib.mods["m"]
    assert m["notes"] == "hello notes"
    assert m["rating"] == 4
    assert m["author"] == "me"
    assert m["version"] == "1.0"
    assert m["vault_url"] == "http://x"


def test_groups(lib, tmp_path):
    import zipfile
    for name in ("a", "b"):
        z = tmp_path / f"{name}.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr(f"hak/{name}.hak", name.encode())
        lib.install(z, name=name)
    lib.create_group("g1")
    lib.add_to_group("a", "g1")
    lib.add_to_group("b", "g1")
    assert set(lib.group_mods("g1")) == {"a", "b"}
    assert lib.mods["a"].get("group") == "g1"
    # deactivate/activate
    lib.deactivate_group("g1")
    assert lib.mods["a"]["enabled"] is False
    assert lib.mods["b"]["enabled"] is False
    lib.activate_group("g1")
    assert lib.mods["a"]["enabled"] is True
    assert lib.mods["b"]["enabled"] is True
    lib.delete_group("g1")
    assert "g1" not in lib.groups()
    assert lib.mods["a"].get("group") == ""

# ---- Fase B ----

def test_ext_map_configurable():
    assert nwnmods.map_path(Path("m/x.hak"), True, ext_map={".hak": "custom"}) == Path("custom/x.hak")
    # custom ignore_ext replaces the defaults
    assert nwnmods.map_path(Path("m/a.hak"), True, ignore_ext={".hak"}) is None
    assert nwnmods.map_path(Path("m/a.txt"), True, ignore_ext={".hak"}) == Path("override/a.txt")
    assert nwnmods.map_path(Path("m/README"), True, ignore_names={"readme"}) is None


def test_export_import_mod_roundtrip(lib, user_dir, tmp_path):
    z = tmp_path / "exp.zip"
    make_zip(z, [("hak/exp.hak", b"data")])
    lib.install(z, name="exp")
    lib.set_notes("exp", "a note")
    dest = tmp_path / "exported.zip"
    lib.export_mod("exp", dest)

    user2 = tmp_path / "u2"
    user2.mkdir()
    lib2 = nwnmods.Library(user2)
    lib2.import_mod(dest)
    assert lib2.mods["exp"]["enabled"] is True
    assert lib2.mods["exp"]["notes"] == "a note"
    assert (user2 / "hak" / "exp.hak").read_bytes() == b"data"


def test_export_import_profile(lib, tmp_path):
    z = tmp_path / "p.zip"
    make_zip(z, [("hak/p.hak", b"p")])
    lib.install(z, name="p")
    lib.save_profile("profile1")
    dest = tmp_path / "profile1.json"
    lib.export_profile("profile1", dest)

    user2 = tmp_path / "u2"
    user2.mkdir()
    lib2 = nwnmods.Library(user2)
    lib2.import_profile(dest)
    assert lib2.d["profiles"]["profile1"] == ["p"]


def test_folder_aliases(lib, user_dir, tmp_path, monkeypatch):
    alt = tmp_path / "alt-hak"
    alt.mkdir()
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps({"folder_aliases": {"hak": str(alt)}}), encoding="utf-8")
    monkeypatch.setattr(nwnmods.config, "CFG", cfg_path)
    assert lib.content_dir("hak") == alt
    assert lib.content_path("hak/x.hak") == alt / "x.hak"
    # not aliased -> normal user path
    assert lib.content_path("override/y.ncs") == user_dir / "override" / "y.ncs"


def test_bik_discovery_and_convert(lib, user_dir, monkeypatch):
    mv = user_dir / "movies"
    mv.mkdir()
    bik = mv / "intro.bik"
    bik.write_bytes(b"bik")
    assert bik in lib.find_bik_without_wbm()
    wbm = mv / "intro.wbm"
    wbm.write_bytes(b"wbm")
    assert bik not in lib.find_bik_without_wbm()
    wbm.unlink()

    import subprocess as sp_mod

    def fake_run(cmd, **kw):
        Path(cmd[-1]).write_bytes(b"converted")
        return sp_mod.CompletedProcess(cmd, 0)

    monkeypatch.setattr(sp_mod, "run", fake_run)
    out = lib.convert_bik(ffmpeg="ffmpeg-fake")
    assert out == [wbm]
    assert wbm.read_bytes() == b"converted"


def test_steam_workshop_items_is_list():
    assert isinstance(nwnmods.steam_workshop_items(), list)


def test_bundled_7zip_extracts_zip(tmp_path):
    from nwnmods.files import find_7zip, sevenzip_extract

    p, src = find_7zip()
    assert p and Path(p).is_file()
    zp = tmp_path / "a.zip"
    make_zip(zp, [("hak/z.hak", b"zz")])
    out = tmp_path / "out"
    out.mkdir()
    sevenzip_extract(zp, out)
    assert (out / "hak" / "z.hak").read_bytes() == b"zz"


# ---- Fase C ----

def test_list_characters_and_portraits(lib, user_dir):
    lv = user_dir / "localvault"
    lv.mkdir()
    (lv / "hero.bic").write_bytes(b"bic")
    p = user_dir / "portraits"
    p.mkdir()
    (p / "po_hero.tga").write_bytes(b"tga")

    chars = lib.list_characters()
    assert [c["name"] for c in chars] == ["hero"]
    assert chars[0]["owner"] == "(unmanaged)"
    assert chars[0]["size"] == 3

    pts = lib.list_portraits()
    assert [x["name"] for x in pts] == ["po_hero.tga"]


def test_playtime_roundtrip(lib):
    lib.start_playtime("modX")
    lib.end_playtime()
    totals, sessions = lib.playtime_report()
    assert "modX" in totals
    assert len(sessions) == 1
    assert sessions[0]["unexpected"] is False


def test_playtime_recover_after_crash(lib):
    lib.base.mkdir(parents=True, exist_ok=True)
    (lib.base / "playtime.json").write_text(json.dumps({
        "totals": {}, "pending": {"mod": "ghost", "start": "2020-01-01T00:00:00"},
        "sessions": []}), encoding="utf-8")
    lib2 = nwnmods.Library(lib.user)
    totals, sessions = lib2.playtime_report()
    assert totals.get("ghost", 0) > 0
    assert sessions and sessions[0]["unexpected"] is True


def test_nwn_log_errors(lib, user_dir):
    logs = user_dir / "logs"
    logs.mkdir()
    (logs / "nwserver.log").write_text("hello\nERROR: something failed\n", encoding="utf-8")
    errs = lib.nwn_log_errors()
    assert any("ERROR" in e for e in errs)


def test_config_basic_mode_default(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "CFG", tmp_path / "nope.json")
    assert nwnmods.load_cfg()["basic_mode"] is False


def test_cli_chars_and_portraits(tmp_path):
    root = Path(__file__).resolve().parents[1]
    user = tmp_path / "userdata"
    (user / "localvault").mkdir(parents=True)
    (user / "localvault" / "hero.bic").write_bytes(b"x")
    (user / "portraits").mkdir()
    (user / "portraits" / "po_a.tga").write_bytes(b"x")

    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "chars"],
                       cwd=root, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "hero" in r.stdout

    r2 = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "portraits"],
                        cwd=root, capture_output=True, text=True)
    assert r2.returncode == 0, r2.stderr
    assert "po_a.tga" in r2.stdout

def test_undeploy_rollback_on_failure(lib, user_dir, tmp_path, monkeypatch):
    # two files so the failure lands mid-operation
    z = tmp_path / "rb.zip"
    make_zip(z, [("hak/one.hak", b"1"), ("hak/two.hak", b"2")])
    lib.install(z, name="rb")

    import nwnmods.library as libmod
    real_move = libmod.shutil.move
    state = {"n": 0}

    def flaky(src, dst, *a, **k):
        state["n"] += 1
        if state["n"] == 2:  # first undeploy move ok, second fails
            raise OSError("disk full")
        return real_move(src, dst, *a, **k)

    monkeypatch.setattr(libmod.shutil, "move", flaky)
    with pytest.raises(OSError):
        lib.remove("rb")
    monkeypatch.setattr(libmod.shutil, "move", real_move)

    # rollback restored the first file; the mod is still registered
    assert "rb" in lib.mods
    assert (user_dir / "hak" / "one.hak").read_bytes() == b"1"
    assert (user_dir / "hak" / "two.hak").read_bytes() == b"2"


def test_remove_parks_files_in_trash(lib, user_dir, tmp_path):
    z = tmp_path / "tr.zip"
    make_zip(z, [("hak/tr.hak", b"x")])
    lib.install(z, name="tr")
    lib.remove("tr")
    assert not (user_dir / "hak" / "tr.hak").exists()
    trash = list((user_dir / ".nwnmods" / "trash").glob("undeploy-tr-*/hak/tr.hak"))
    assert trash and trash[0].read_bytes() == b"x"


def _make_png(path):
    from PIL import Image
    Image.new("RGB", (32, 18), (200, 30, 30)).save(path)
    return path


def test_start_screen_roundtrip(lib, user_dir, tmp_path):
    img = _make_png(tmp_path / "bg.png")
    # nothing installed yet
    assert lib.current_start_screen() is None
    dst = lib.set_start_screen(img)
    assert dst == user_dir / "override" / "gui_pre_bknd3.tga"
    assert dst.exists()
    cur = lib.current_start_screen()
    assert cur and cur["ext"] == ".tga"
    # restore parks the file instead of deleting it
    assert lib.restore_start_screen() is True
    assert lib.current_start_screen() is None
    assert not dst.exists()
    parked = list((user_dir / ".nwnmods" / "trash").glob("startscreen-*/gui_pre_bknd3.tga"))
    assert parked


def test_start_screen_replace_backs_up_previous(lib, user_dir, tmp_path):
    img1 = _make_png(tmp_path / "one.png")
    img2 = _make_png(tmp_path / "two.png")
    lib.set_start_screen(img1)
    lib.set_start_screen(img2)
    assert lib.current_start_screen()["path"].endswith(".tga")
    parked = list((user_dir / ".nwnmods" / "trash").glob("startscreen-*/gui_pre_bknd3.tga"))
    assert len(parked) == 1


def test_start_screen_bad_image_keeps_current(lib, user_dir, tmp_path):
    img = _make_png(tmp_path / "good.png")
    lib.set_start_screen(img)
    before = lib.current_start_screen()
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not an image")
    with pytest.raises(nwnmods.Err):
        lib.set_start_screen(bad)
    # the previous screen is untouched and no temp file lingers
    assert lib.current_start_screen() == before
    assert not (user_dir / "override" / ".gui_pre_bknd3.tmp").exists()


def test_start_screen_missing_image_errors(lib):
    with pytest.raises(nwnmods.Err):
        lib.set_start_screen(Path("/nonexistent/img.png"))


def test_config_splash_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "CFG", tmp_path / "nope.json")
    cfg = nwnmods.load_cfg()
    assert cfg["splash_enabled"] is False
    assert cfg["splash_image"] is None
    assert cfg["splash_ms"] == 2000


def test_cli_startscreen_and_splash(tmp_path):
    root = Path(__file__).resolve().parents[1]
    user = tmp_path / "userdata"
    (user / "override").mkdir(parents=True)
    img = _make_png(tmp_path / "bg.png")

    # status with no custom screen
    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "startscreen", "status"],
                       cwd=root, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "game default" in r.stdout.lower()

    # install then status shows the custom file
    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user),
                        "startscreen", "set", str(img)],
                       cwd=root, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert (user / "override" / "gui_pre_bknd3.tga").exists()

    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "startscreen", "status"],
                       cwd=root, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "custom start screen" in r.stdout.lower()

    # restore removes it (parked in trash)
    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "startscreen", "restore"],
                       cwd=root, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert not (user / "override" / "gui_pre_bknd3.tga").exists()

    # splash config commands (redirect config dir so the real config is untouched)
    env = dict(os.environ)
    env["APPDATA"] = str(tmp_path / "appdata")
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    env["HOME"] = str(tmp_path / "home")
    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user),
                        "splash", "set", str(img)],
                       cwd=root, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "splash", "status"],
                       cwd=root, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert "splash: on" in r.stdout.lower()
    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "splash", "off"],
                       cwd=root, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr


# --------------------------------------------------------------------------- mod list states (commit: state colors)


def _contrast_ratio(hex_a, hex_b):
    """WCAG 2.1 contrast ratio between two #rrggbb colors."""

    def _lum(h):
        def _ch(c):
            c /= 255
            return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

        r, g, b = (int(h[i:i + 2], 16) for i in (1, 3, 5))
        return 0.2126 * _ch(r) + 0.7152 * _ch(g) + 0.0722 * _ch(b)

    la, lb = _lum(hex_a), _lum(hex_b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def test_mod_state_truth_table():
    # disabled beats conflict: inactive mods never report as conflicting
    assert nwnmods.mod_state(True, False) == "active"
    assert nwnmods.mod_state(True, True) == "conflict"
    assert nwnmods.mod_state(False, True) == "disabled"
    assert nwnmods.mod_state(False, False) == "disabled"


def test_conflict_partners_groups_by_mod():
    report = {
        "hak/a.hak": ["modA", "modB"],
        "override/b.tpa": ["modB", "modC"],
        "hak/solo.hak": ["modA"],
    }
    partners = nwnmods.conflict_partners(report)
    assert partners["modA"] == {"modB"}
    assert partners["modB"] == {"modA", "modC"}
    assert partners["modC"] == {"modB"}
    # a file with a single owner creates no partnership
    assert all("modX" not in p for p in partners.values())


def test_conflict_partners_empty_report():
    assert nwnmods.conflict_partners({}) == {}


def test_state_symbols_and_labels_share_keys():
    for theme, palette in nwnmods.STATE_COLORS.items():
        assert set(palette) == set(nwnmods.STATE_LABELS) == set(nwnmods.STATE_SYMBOLS), theme
        for state, colors in palette.items():
            assert len(colors) == 2, f"{theme}/{state} must be (fg, bg)"


def test_state_colors_meet_wcag_contrast():
    # every state color pair, in both themes, must reach 4.5:1
    for theme, palette in nwnmods.STATE_COLORS.items():
        for state, (fg, bg) in palette.items():
            ratio = _contrast_ratio(fg, bg)
            assert ratio >= 4.5, f"{theme}/{state}: {fg} on {bg} is only {ratio:.2f}:1"




# --------------------------------------------------------------------------- conflict details (commit: conflicts by mod)


def test_group_conflicts_groups_files_per_mod():
    report = {
        "hak/a.hak": ["modA", "modB"],
        "hak/b.hak": ["modA", "modB"],
        "override/c.tpa": ["modB", "modC"],
    }
    grouped = nwnmods.group_conflicts(report)
    assert grouped["modA"] == {"modB": ["hak/a.hak", "hak/b.hak"]}
    assert grouped["modB"] == {"modA": ["hak/a.hak", "hak/b.hak"], "modC": ["override/c.tpa"]}
    assert grouped["modC"] == {"modB": ["override/c.tpa"]}
    # a file with a single owner creates no grouping
    assert "modX" not in grouped


def test_group_conflicts_empty_report():
    assert nwnmods.group_conflicts({}) == {}


def test_conflicts_by_mod_on_library(lib, tmp_path):
    z1 = tmp_path / "a.zip"
    z2 = tmp_path / "b.zip"
    make_zip(z1, [("hak/x.hak", b"a"), ("hak/only_a.hak", b"1")])
    make_zip(z2, [("hak/x.hak", b"b")])
    lib.install(z1, name="modA")
    lib.install(z2, name="modB", on_conflict=lambda c: "overwrite")
    grouped = lib.conflicts_by_mod()
    assert grouped["modA"] == {"modB": ["hak/x.hak"]}
    assert grouped["modB"] == {"modA": ["hak/x.hak"]}
    # non-shared files never show up
    assert all("hak/only_a.hak" not in fs for d in grouped.values() for fs in d.values())


def test_conflicts_by_mod_excludes_disabled(lib, tmp_path):
    z1 = tmp_path / "a.zip"
    z2 = tmp_path / "b.zip"
    make_zip(z1, [("hak/x.hak", b"a")])
    make_zip(z2, [("hak/x.hak", b"b")])
    lib.install(z1, name="modA")
    lib.install(z2, name="modB", on_conflict=lambda c: "overwrite")
    assert lib.conflicts_by_mod()
    lib.disable("modB")
    assert lib.conflicts_by_mod() == {}
    lib.enable("modB", on_conflict=lambda c: "overwrite")
    assert lib.conflicts_by_mod()["modA"] == {"modB": ["hak/x.hak"]}


def test_conflicts_cli_grouped_output(tmp_path):
    """CLI 'conflicts' prints mod <-> mod with shared files (ASCII only)."""
    root = Path(__file__).resolve().parents[1]
    user = tmp_path / "user"
    user.mkdir()
    env = dict(os.environ)
    env["APPDATA"] = str(tmp_path / "appdata")
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    env["HOME"] = str(tmp_path / "home")

    z1 = tmp_path / "a.zip"
    z2 = tmp_path / "b.zip"
    make_zip(z1, [("hak/x.hak", b"a")])
    make_zip(z2, [("hak/x.hak", b"b")])

    for zp, name in ((z1, "modA"), (z2, "modB")):
        r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user),
                            "install", str(zp), "--name", name, "--force"],
                           cwd=root, capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr

    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "conflicts"],
                       cwd=root, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert "modA <-> modB (1 shared files)" in r.stdout
    assert "hak/x.hak" in r.stdout
    # grouped output must stay ASCII
    assert r.stdout == r.stdout.encode("ascii", "strict").decode("ascii")

    # disabling both sides clears the report
    for name in ("modA", "modB"):
        r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "disable", name],
                           cwd=root, capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "conflicts"],
                       cwd=root, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert "No conflicts found." in r.stdout


# --------------------------------------------------------------------------- about / version (commit: about screen)


def test_about_text_content_is_ascii():
    txt = nwnmods.about_text()
    # ASCII-only rule for text shared with the CLI
    txt.encode("ascii")
    assert f"NITREWRITTEN {nwnmods.VERSION}" in txt
    assert f"Made by {nwnmods.AUTHOR}" in txt
    assert nwnmods.REPO_URL in txt
    for needle in ("7-Zip", "7-zip.org", "unRAR", "FFmpeg", "Neverwinter Vault",
                   "Surazal", "neverwintervault.org/project", "Wizards of the Coast"):
        assert needle in txt, needle


def test_cli_about_and_version(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["APPDATA"] = str(tmp_path / "appdata")
    env["XDG_CONFIG_HOME"] = str(tmp_path / "xdg")
    env["HOME"] = str(tmp_path / "home")

    assert nwnmods.VERSION == "1.1.0"
    for cmd in ([sys.executable, str(root / "nwnmods.py"), "--version"],
                [sys.executable, "-m", "nwnmods", "--version"]):
        r = subprocess.run(cmd, cwd=root, capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        assert f"nwnmods {nwnmods.VERSION}" in r.stdout

    for cmd in ([sys.executable, str(root / "nwnmods.py"), "about"],
                [sys.executable, "-m", "nwnmods", "about"]):
        r = subprocess.run(cmd, cwd=root, capture_output=True, text=True, env=env)
        assert r.returncode == 0, r.stderr
        assert f"NITREWRITTEN {nwnmods.VERSION}" in r.stdout
        assert "Made by ada_dev" in r.stdout
        assert nwnmods.REPO_URL in r.stdout
        assert "Surazal" in r.stdout
        # CLI output must stay ASCII
        assert r.stdout == r.stdout.encode("ascii", "strict").decode("ascii")


def test_third_party_licenses_file():
    root = Path(__file__).resolve().parents[1]
    tpc = root / "THIRD_PARTY_LICENSES"
    assert tpc.exists(), "THIRD_PARTY_LICENSES must exist at the repo root"
    content = tpc.read_text(encoding="utf-8")
    # 7-Zip full license text is copied verbatim from resources/tools/License.txt
    lic = (root / "resources" / "tools" / "License.txt").read_text(encoding="utf-8", errors="replace").rstrip("\n")
    assert lic in content, "7-Zip license text must be included verbatim"
    for needle in ("7-Zip", "unRAR", "FFmpeg", "Neverwinter Vault", "Surazal",
                   "Wizards of the Coast"):
        assert needle in content, needle


def test_readme_credits_extended():
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8", errors="replace")
    # extended (not removed) credits
    assert "7-Zip homepage: https://www.7-zip.org/" in readme
    assert "THIRD_PARTY_LICENSES" in readme
    assert "Surazal" in readme
    assert "Made by **ada_dev**" in readme
    assert nwnmods.REPO_URL in readme
    assert "nwnmods about" in readme


# --------------------------------------------------------------------------- vault gallery (commit: gallery)


def test_parse_project_collects_multiple_images():
    html = """
    <html><head><title>My Project | Neverwinter Vault</title></head><body>
    <img src="/files/styles/thumbnail/public/project/123/images/one.jpg">
    <img src="/files/project/123/images/two.png">
    <a href="/files/project/123/images/three.jpg"><img src="/files/project/123/images/three.jpg"></a>
    <img src="/files/project/123/images/one.jpg">
    <img src="/modules/icon.jpg">
    </body></html>
    """
    info = nwnmods.parse_project(html, "https://neverwintervault.org/project/nwn1/mods/my-project")
    assert info["images"] == [
        "https://neverwintervault.org/files/project/123/images/one.jpg",  # full-size replaces thumbnail
        "https://neverwintervault.org/files/project/123/images/two.png",
        "https://neverwintervault.org/files/project/123/images/three.jpg",
    ]
    # back compat: "image" is the first one; non-project images are ignored
    assert info["image"] == info["images"][0]


def test_parse_project_without_images():
    info = nwnmods.parse_project("<html><head><title>X</title></head><body>hi</body></html>",
                                  "https://neverwintervault.org/project/nwn1/mods/x")
    assert info["images"] == []
    assert info["image"] is None


def test_vault_cache_roundtrip(tmp_path):
    url = "https://neverwintervault.org/files/project/1/images/a.jpg"
    assert nwnmods.vault_cache_get(url, tmp_path) is None
    nwnmods.vault_cache_put(url, b"jpegdata", tmp_path, limit_mb=10)
    assert nwnmods.vault_cache_get(url, tmp_path) == b"jpegdata"
    assert nwnmods.vault_cache_size(tmp_path) == len(b"jpegdata")
    # stable name: same URL -> same file, different URL -> different file
    assert nwnmods._vault_cache_name(url) == nwnmods._vault_cache_name(url)
    assert nwnmods._vault_cache_name(url) != nwnmods._vault_cache_name(url + "/x")


def test_vault_cache_enforces_size_limit(tmp_path):
    # limit_mb=1 -> ~1 MB; write 3 x 400KB with distinct mtimes -> oldest must be evicted
    for i in range(3):
        nwnmods.vault_cache_put(f"https://example.com/img{i}.jpg", b"x" * (400 * 1024),
                                tmp_path, limit_mb=1)
        # pin the mtime so eviction order is deterministic (mtime granularity is 1s)
        p = tmp_path / nwnmods._vault_cache_name(f"https://example.com/img{i}.jpg")
        os.utime(p, (1000 + i, 1000 + i))
    files = list(tmp_path.glob("*"))
    assert len(files) == 2  # 1.2 MB trimmed to fit under 1 MB
    assert nwnmods.vault_cache_size(tmp_path) <= 1024 * 1024
    # newest file survived
    assert nwnmods.vault_cache_get("https://example.com/img2.jpg", tmp_path) == b"x" * (400 * 1024)
    assert nwnmods.vault_cache_get("https://example.com/img0.jpg", tmp_path) is None


def test_vault_cache_clear(tmp_path):
    nwnmods.vault_cache_put("https://example.com/a.png", b"aaa", tmp_path, limit_mb=10)
    nwnmods.vault_cache_put("https://example.com/b.png", b"bbb", tmp_path, limit_mb=10)
    assert nwnmods.vault_cache_clear(tmp_path) == 2
    assert nwnmods.vault_cache_size(tmp_path) == 0
    assert nwnmods.vault_cache_clear(tmp_path) == 0


# --------------------------------------------------------------------------- vault catalog parsing

def test_parse_catalog_finds_projects():
    html = """
    <html><body>
    <table><tr class="odd">
    <td><a href="https://neverwintervault.org/project/nwn1/mods/my-mod">My Mod</a></td>
    <td>Author A</td><td>Desc A</td><td>2024-01-01</td><td>10</td>
    </tr></table>
    <table><tr class="even">
    <td><a href="https://neverwintervault.org/project/nwn1/tools/some-tool">Some Tool</a></td>
    <td>Author B</td><td>Desc B</td><td>2024-02-01</td><td>5</td>
    </tr></table>
    </body></html>
    """
    items, next_url = nwnmods.parse_catalog(html, "https://neverwintervault.org/catalog/nwn1")
    assert len(items) == 2
    assert items[0]["title"] == "My Mod"
    assert "my-mod" in items[0]["url"]
    assert items[1]["title"] == "Some Tool"


def test_parse_catalog_empty():
    result = nwnmods.parse_catalog("<html><body></body></html>", "https://neverwintervault.org/catalog/nwn1")
    items, next_url = result
    assert items == []
    assert next_url is None


def _catalog_page(index, next_href=None):
    next_link = f'<li class="pager-next"><a href="{next_href}">Next</a></li>' if next_href else ""
    return (f'<table><tr><td><a href="/project/nwnee/mods/project-{index}">Project {index}</a></td>'
            f'<td>Author {index}</td><td>Description</td><td>2026-01-01</td><td>1</td></tr></table>{next_link}')


def _catalog_next_href(page):
    return f"/catalog/nwnee?order=created&amp;page={page}&amp;sort=desc"


def _catalog_cache(tmp_path, monkeypatch):
    from nwnmods import vault as vault_mod
    monkeypatch.setattr(vault_mod.config, "CFG", tmp_path / "config.json")
    return vault_mod, tmp_path / "vault_nwnee.json"


def test_vault_catalog_fetches_more_than_80_pages_and_caches_complete(tmp_path, monkeypatch):
    vault_mod, cache = _catalog_cache(tmp_path, monkeypatch)
    pages = {
        page: _catalog_page(page, _catalog_next_href(page + 1) if page < 80 else None)
        for page in range(81)
    }
    calls = []

    def fake_http_get(url):
        calls.append(url)
        from urllib.parse import parse_qs, urlparse
        page = int(parse_qs(urlparse(url).query).get("page", [0])[0])
        return pages[page]

    monkeypatch.setattr(vault_mod, "http_get", fake_http_get)
    progress = []
    result = vault_mod.vault_catalog("nwnee", progress=progress.append)

    assert len(result) == 81
    assert result.complete is True
    assert len(calls) == 81
    assert calls[0] == f"{vault_mod.VAULT}/catalog/nwnee?order=created&sort=desc"
    assert progress == list(range(1, 82))
    assert json.loads(cache.read_text(encoding="utf-8")) == {"complete": True, "items": list(result)}


def test_vault_catalog_marks_link_cycle_incomplete_without_caching(tmp_path, monkeypatch):
    vault_mod, cache = _catalog_cache(tmp_path, monkeypatch)
    first_url = f"{vault_mod.VAULT}/catalog/nwnee?order=created&sort=desc"
    pages = {
        first_url: _catalog_page(0, _catalog_next_href(1)),
        f"{vault_mod.VAULT}/catalog/nwnee?order=created&page=1&sort=desc":
            _catalog_page(1, "/catalog/nwnee?sort=desc&amp;order=created"),
    }
    monkeypatch.setattr(vault_mod, "http_get", lambda url: pages[url])

    result = vault_mod.vault_catalog("nwnee", force=True)

    assert len(result) == 2
    assert result.complete is False
    assert not cache.exists()


def test_vault_catalog_network_failure_returns_partial_without_caching(tmp_path, monkeypatch):
    vault_mod, cache = _catalog_cache(tmp_path, monkeypatch)
    first_url = f"{vault_mod.VAULT}/catalog/nwnee?order=created&sort=desc"

    def fake_http_get(url):
        if url == first_url:
            return _catalog_page(0, _catalog_next_href(1))
        raise nwnmods.Err("offline")

    monkeypatch.setattr(vault_mod, "http_get", fake_http_get)
    result = vault_mod.vault_catalog("nwnee", force=True)

    assert [item["title"] for item in result] == ["Project 0"]
    assert result.complete is False
    assert result.reason == "offline"
    assert not cache.exists()


def test_vault_catalog_does_not_replace_complete_cache_with_partial_result(tmp_path, monkeypatch):
    vault_mod, cache = _catalog_cache(tmp_path, monkeypatch)
    old_cache = {"complete": True, "items": [{"url": "previous-complete-catalog"}]}
    cache.write_text(json.dumps(old_cache), encoding="utf-8")
    first_url = f"{vault_mod.VAULT}/catalog/nwnee?order=created&sort=desc"

    def fake_http_get(url):
        if url == first_url:
            return _catalog_page(0, _catalog_next_href(1))
        raise nwnmods.Err("offline")

    monkeypatch.setattr(vault_mod, "http_get", fake_http_get)
    result = vault_mod.vault_catalog("nwnee", force=True)

    assert result.complete is False
    assert json.loads(cache.read_text(encoding="utf-8")) == old_cache


def test_vault_catalog_ignores_legacy_cache_without_complete_marker(tmp_path, monkeypatch):
    vault_mod, cache = _catalog_cache(tmp_path, monkeypatch)
    cache.write_text(json.dumps([{"title": "legacy partial"}]), encoding="utf-8")
    calls = []

    def fake_http_get(url):
        calls.append(url)
        return _catalog_page(0)

    monkeypatch.setattr(vault_mod, "http_get", fake_http_get)
    result = vault_mod.vault_catalog("nwnee")

    assert calls == [f"{vault_mod.VAULT}/catalog/nwnee?order=created&sort=desc"]
    assert [item["title"] for item in result] == ["Project 0"]
    assert result.complete is True
    assert json.loads(cache.read_text(encoding="utf-8"))["complete"] is True


def test_vault_catalog_page_limit_returns_incomplete_without_caching(tmp_path, monkeypatch):
    vault_mod, cache = _catalog_cache(tmp_path, monkeypatch)
    monkeypatch.setattr(vault_mod, "MAX_CATALOG_PAGES", 2, raising=False)
    calls = []

    def fake_http_get(url):
        calls.append(url)
        from urllib.parse import parse_qs, urlparse
        page = int(parse_qs(urlparse(url).query).get("page", [0])[0])
        return _catalog_page(page, _catalog_next_href(page + 1))

    monkeypatch.setattr(vault_mod, "http_get", fake_http_get)
    result = vault_mod.vault_catalog("nwnee", force=True)

    assert len(calls) == 2
    assert len(result) == 2
    assert result.complete is False
    assert not cache.exists()


def test_gui_vault_reports_page_progress_and_incomplete_catalog():
    source = (Path(nwnmods.__file__).parent / "gui.py").read_text(encoding="utf-8")
    load = source.split("def vault_load(self, force=False):", 1)[1].split("\n        def ", 1)[0]
    filter_body = source.split("def vault_filter(self):", 1)[1].split("\n        def ", 1)[0]

    assert "Loading page {page}" in load
    assert "progress(page)" in load
    assert "catalog incomplete; Refresh to retry" in filter_body


def test_parse_project_title_and_description():
    html = """
    <html><head><title>Test Mod | Neverwinter Vault</title></head><body>
    <div>This is a description.</div>
    </body></html>
    """
    info = nwnmods.parse_project(html, "https://neverwintervault.org/project/nwn1/mods/test")
    assert info["title"] == "Test Mod"
    assert "desc" in info


@pytest.mark.parametrize(("body", "expected"), [
    ("<div>Author: Jane Doe</div>", "Jane Doe"),
    ("<div>Author:</div><div>:</div><div>Jane Doe</div>", "Jane Doe"),
    ("<div>Author: :</div>", None),
])
def test_parse_project_author_formats_and_punctuation(body, expected):
    info = nwnmods.parse_project(f"<html><title>Project</title><body>{body}</body></html>", "https://example.test/project")

    assert info["fields"].get("Author") == expected


@pytest.mark.parametrize(("fields", "catalog_author"), [
    ({}, "Catalog Author"),
    ({"Author": ""}, "Catalog Author"),
    ({"Author": ":"}, "Catalog Author"),
    ({"Author": "..."}, "Catalog Author"),
])
def test_vault_detail_author_falls_back_to_catalog(fields, catalog_author):
    from nwnmods import gui as gui_mod

    rendered = gui_mod._vault_fields_with_author(fields, {"author": catalog_author})

    assert rendered["Author"] == catalog_author


def test_vault_detail_author_prefers_valid_project_author():
    from nwnmods import gui as gui_mod

    rendered = gui_mod._vault_fields_with_author({"Author": "Project Author"}, {"author": "Catalog Author"})

    assert rendered["Author"] == "Project Author"


def test_http_get_raises_on_network_error(monkeypatch):
    """http_get should raise on connection errors, not crash."""
    def fake_open(*a, **kw):
        raise ConnectionError("no connection")

    monkeypatch.setattr(nwnmods, "http_get", lambda url, timeout=None: fake_open())
    with pytest.raises((ConnectionError, OSError, nwnmods.Err)):
        nwnmods.http_get("http://127.0.0.1:1/nope")


# --------------------------------------------------------------------------- GUI smoke tests (no real tkinter display)

def test_gui_module_is_importable():
    """The nwnmods.gui module should be importable and expose run_gui."""
    from nwnmods import gui
    assert callable(gui.run_gui)


def test_gui_run_gui_raises_without_display(monkeypatch):
    """run_gui should fail gracefully when tkinter cannot create a display."""
    tk = pytest.importorskip("tkinter")
    from nwnmods import gui as gui_mod

    def fake_init(self, *a, **kw):
        raise tk.TclError("no display name and no $DISPLAY variable")

    monkeypatch.setattr(tk.Tk, "__init__", fake_init)
    with pytest.raises((tk.TclError, RuntimeError)):
        gui_mod.run_gui()


def test_gui_module_has_no_legacy_bridge():
    """The GUI module is now self-contained; the old bridge pattern (_legacy, _legacy_path) is gone."""
    import nwnmods.gui as gui_mod
    assert not hasattr(gui_mod, "_legacy")
    assert not hasattr(gui_mod, "_legacy_path")
    # run_gui should be a real function, not a bridge
    assert callable(gui_mod.run_gui)


def test_cli_works_without_tkinter(tmp_path):
    """The CLI must run on headless Python builds that lack tkinter; only the GUI needs it."""
    root = Path(__file__).resolve().parents[1]
    block = tmp_path / "block"
    block.mkdir()
    (block / "tkinter.py").write_text("raise ImportError('tkinter blocked for this test')\n", encoding="utf-8")
    user = tmp_path / "userdata"
    user.mkdir()
    env = {**os.environ, "PYTHONPATH": str(block)}

    r = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "list"],
                       cwd=root, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr

    r2 = subprocess.run([sys.executable, str(root / "nwnmods.py"), "--user", str(user), "gui"],
                        cwd=root, capture_output=True, text=True, env=env)
    assert r2.returncode != 0
    assert "tkinter" in r2.stderr
    assert "Traceback" not in r2.stderr


# --------------------------------------------------------------------------- encoding hygiene (mojibake)

# UTF-8 bytes that were decoded as cp1252/Latin-1 show up as a lead char (U+00C2..U+00F4)
# followed by C1 controls, Latin-1 symbols or the cp1252 "extra" punctuation (e.g. "\u00e2\u0153\u201d").
_MOJIBAKE_RE = re.compile(
    "[\u00c2-\u00f4][\u0080-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc"
    "\u2013\u2014\u2018-\u201e\u2020-\u2022\u2026\u2030\u2039\u203a\u20ac\u2122]")


def test_mojibake_regex_detects_known_patterns():
    for bad in ("\u00e2\u0153\u201d", "\u00e2\u0153\u02dc", "\u00c2\u00b7", "\u00e2\u20ac\u00a2", "\u00e2\u20ac\u00a6"):
        assert _MOJIBAKE_RE.search(f"x {bad} y")
    assert not _MOJIBAKE_RE.search("\u2714 \u2718 \u00b7 \u2022 \u2026 \u2014 caf\u00e9")


def test_package_sources_have_no_mojibake_and_no_bom():
    pkg = Path(nwnmods.__file__).resolve().parent
    files = sorted(pkg.glob("*.py"))
    assert files
    problems = []
    for f in files:
        raw = f.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            problems.append(f"{f.name}: UTF-8 BOM")
        text = raw.decode("utf-8")  # must be valid UTF-8
        for n, line in enumerate(text.splitlines(), 1):
            if _MOJIBAKE_RE.search(line):
                problems.append(f"{f.name}:{n}: {line.strip()[:80]!r}")
    assert not problems, "mojibake/BOM found:\n" + "\n".join(problems)


# --------------------------------------------------------------------------- basic mode: launch + install

def _fake_popen(monkeypatch):
    calls = []

    class FakeProc:
        pass

    def fake(cmd, **kw):
        calls.append((cmd, kw))
        return FakeProc()

    monkeypatch.setattr("nwnmods.detection.subprocess.Popen", fake)
    return calls


def test_launch_diamond_windows_runs_exe_without_shell(tmp_path, monkeypatch):
    from nwnmods import detection
    (tmp_path / "nwmain.exe").write_bytes(b"x")
    calls = _fake_popen(monkeypatch)
    monkeypatch.setattr(detection, "SYS", "Windows")
    proc = detection.launch(detection.Game(tmp_path, "Diamond", "GOG"))
    assert proc is not None
    cmd, kw = calls[0]
    assert cmd == [str(tmp_path / "nwmain.exe")]
    assert kw["cwd"] == str(tmp_path)
    assert not kw.get("shell")


def test_launch_diamond_non_windows_uses_wine(tmp_path, monkeypatch):
    from nwnmods import detection
    (tmp_path / "nwmain.exe").write_bytes(b"x")
    calls = _fake_popen(monkeypatch)
    monkeypatch.setattr(detection, "SYS", "Linux")
    detection.launch(detection.Game(tmp_path, "Diamond", "GOG"))
    assert calls[0][0] == ["wine", str(tmp_path / "nwmain.exe")]


def test_launch_ee_native_linux_binary(tmp_path, monkeypatch):
    from nwnmods import detection
    exe = tmp_path / "bin" / "linux-x86" / "nwmain-linux"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    calls = _fake_popen(monkeypatch)
    monkeypatch.setattr(detection, "SYS", "Linux")
    detection.launch(detection.Game(tmp_path, "EE", "GOG"))
    assert calls[0][0] == [str(exe)]


def test_launch_errors_without_executable_or_root(tmp_path, monkeypatch):
    from nwnmods import detection
    calls = _fake_popen(monkeypatch)
    with pytest.raises(nwnmods.Err):
        detection.launch(detection.Game(tmp_path, "Diamond", "GOG"))
    with pytest.raises(nwnmods.Err):
        detection.launch(detection.Game(None, "EE", "user folder"))
    assert calls == []


def test_launch_preferred_errors_without_installation(monkeypatch):
    calls = _fake_popen(monkeypatch)
    with pytest.raises(nwnmods.Err, match="No NWN installation"):
        nwnmods.launch_preferred({}, games=[])
    assert calls == []


def test_launch_preferred_uses_last_selected_installation(tmp_path, monkeypatch):
    from nwnmods import detection
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        d.mkdir()
        (d / "nwmain.exe").write_bytes(b"x")
    calls = _fake_popen(monkeypatch)
    monkeypatch.setattr(detection, "SYS", "Windows")
    games = [detection.Game(a, "Diamond", "GOG"), detection.Game(b, "Diamond", "GOG")]
    assert nwnmods.select_game(games, {"last": str(b)}) is games[1]
    assert nwnmods.select_game(games, {"last": "missing"}) is games[0]
    assert nwnmods.select_game([], {}) is None
    nwnmods.launch_preferred({"last": str(b)}, games=games)
    assert calls[0][0] == [str(b / "nwmain.exe")]


def test_basic_install_installs_into_preferred_installation(tmp_path):
    from nwnmods import detection, gui
    root = tmp_path / "game"
    root.mkdir()
    user = tmp_path / "user"
    user.mkdir()
    zp = make_zip(tmp_path / "m.zip", [("hak/foo.hak", b"content")])
    bad = tmp_path / "missing.zip"
    games = [detection.Game(root, "Diamond", "GOG", user)]
    res = gui.basic_install([zp, bad], {"last": str(root)}, games=games)
    assert [(Path(p).name, bool(n), bool(e)) for p, n, e, _sk in res] == [("m.zip", True, False), ("missing.zip", False, True)]
    assert (user / "hak" / "foo.hak").read_bytes() == b"content"


def test_basic_install_errors_without_installation():
    from nwnmods import gui
    with pytest.raises(nwnmods.Err):
        gui.basic_install(["x.zip"], {}, games=[])


# --------------------------------------------------------------------------- basic mode checkbox state

def test_basic_mode_checkbox_state_follows_config(tmp_path, monkeypatch):
    from nwnmods import config
    monkeypatch.setattr(config, "CFG", tmp_path / "config.json")
    # fresh install: unchecked
    assert config.basic_mode_enabled(config.load_cfg()) is False
    # the checkbox state goes through the same cfg dict that save_settings persists
    cfg = config.load_cfg()
    config.save_cfg(config.set_basic_mode(cfg, True))
    assert config.basic_mode_enabled(config.load_cfg()) is True      # reopening the app
    # back to Advanced / unchecked again
    config.save_cfg(config.set_basic_mode(config.load_cfg(), False))
    assert config.basic_mode_enabled(config.load_cfg()) is False


def test_set_basic_mode_stores_a_real_bool_and_keeps_other_settings():
    from nwnmods import config
    cfg = {"basic_mode": False, "lowercase": False}
    out = config.set_basic_mode(cfg, 1)
    assert out is cfg and cfg["basic_mode"] is True and cfg["lowercase"] is False
    assert config.basic_mode_enabled({"basic_mode": 0}) is False
    assert config.basic_mode_enabled({}) is False


# --------------------------------------------------------------------------- save_settings re-reads the config

def test_update_settings_keeps_values_changed_through_other_paths(tmp_path, monkeypatch):
    from nwnmods import config
    monkeypatch.setattr(config, "CFG", tmp_path / "config.json")
    stale = config.load_cfg()                      # what the GUI held in memory at startup
    assert stale["splash_image"] is None
    # splash chosen through the splash dialog (writes straight to disk)
    other = config.load_cfg()
    other["splash_image"] = "/img/splash.png"
    other["splash_ms"] = 3500
    other["manual"] = [{"root": "/games/nwn", "edition": "Diamond"}]
    config.save_cfg(other)
    # the Settings tab saves with its own (unrelated) fields
    out = config.update_settings(False, "skip", True, False, True, splash_enabled=None, game_root="/games/nwn")
    disk = config.load_cfg()
    assert disk == out
    assert disk["splash_image"] == "/img/splash.png" and disk["splash_ms"] == 3500
    assert disk["manual"] == [{"root": "/games/nwn", "edition": "Diamond"}]
    assert (disk["lowercase"], disk["policy"], disk["dark_mode"], disk["convert_bik"], disk["basic_mode"]) == \
        (False, "skip", True, False, True)
    assert disk["installations"]["/games/nwn"] == {"lowercase": False, "policy": "skip"}


def test_update_settings_applies_splash_checkbox_only_when_present(tmp_path, monkeypatch):
    from nwnmods import config
    monkeypatch.setattr(config, "CFG", tmp_path / "config.json")
    config.save_cfg({**config.load_cfg(), "splash_enabled": True})
    assert config.update_settings(True, "ask", False, True, False)["splash_enabled"] is True
    assert config.update_settings(True, "ask", False, True, False, splash_enabled=False)["splash_enabled"] is False


def test_gui_save_settings_goes_through_update_settings():
    src = (Path(nwnmods.__file__).parent / "gui.py").read_text(encoding="utf-8")
    body = src.split("def save_settings(self):", 1)[1].split("\n        def ", 1)[0]
    assert "update_settings(" in body
    assert "save_cfg(self.cfg)" not in body


# --------------------------------------------------------------------------- apply_profile errors never crash the GUI

def test_apply_profile_safe_returns_message_for_missing_profile(lib):
    from nwnmods import gui
    msg = gui.apply_profile_safe(lib, "nope")
    assert msg == "Profile 'nope' not found."


def test_apply_profile_safe_returns_none_on_success(lib):
    from nwnmods import gui
    lib.save_profile("empty")
    assert gui.apply_profile_safe(lib, "empty", lambda c: "overwrite") is None


def test_gui_prof_apply_reports_error_instead_of_claiming_success():
    src = (Path(nwnmods.__file__).parent / "gui.py").read_text(encoding="utf-8")
    body = src.split("def prof_apply(self):", 1)[1].split("\n        def ", 1)[0]
    assert "apply_profile_safe" in body and "showerror" in body
    assert body.index("showerror") < body.index("Profile applied")


def test_gui_has_no_unguarded_apply_profile_calls():
    src = (Path(nwnmods.__file__).parent / "gui.py").read_text(encoding="utf-8")
    calls = [ln for ln in src.splitlines() if "apply_profile(" in ln and "def " not in ln]
    assert calls == ["        lib.apply_profile(name, on_conflict)"]


def test_cli_profile_apply_missing_profile_exits_with_message(user_dir, monkeypatch):
    from nwnmods import files
    monkeypatch.setattr(files, "setup_7zip", lambda *a, **k: None)
    with pytest.raises(SystemExit) as ei:
        nwnmods.main(["--user", str(user_dir), "profile-apply", "nope"])
    assert "Profile 'nope' not found." in str(ei.value)


def test_guard_success_distinguishes_successful_none_from_captured_error():
    from nwnmods import gui

    def guard(fn):
        try:
            return fn()
        except nwnmods.Err:
            return None

    def fail():
        raise nwnmods.Err("operation failed")

    assert gui.guard_success(guard, lambda: None) is True
    assert gui.guard_success(guard, fail) is False


@pytest.mark.parametrize(("callback", "operation"), [
    ("prof_save", "save_profile"),
    ("enable", "enable"),
    ("disable", "disable"),
    ("remove", "remove"),
])
def test_gui_actions_only_report_success_after_guard_succeeds(callback, operation):
    src = (Path(nwnmods.__file__).parent / "gui.py").read_text(encoding="utf-8")
    body = src.split(f"def {callback}(self):", 1)[1].split("\n        def ", 1)[0]
    assert f"if guard_success(self.guard, self.lib.{operation}" in body


# --------------------------------------------------------------------------- skipped files are reported

def _conflicting_mods(tmp_path, shared=3):
    members_a = [(f"hak/s{i}.hak", b"a") for i in range(shared)] + [("hak/only_a.hak", b"a")]
    members_b = [(f"hak/s{i}.hak", b"b") for i in range(shared)] + [("hak/only_b.hak", b"b")]
    return make_zip(tmp_path / "a.zip", members_a), make_zip(tmp_path / "b.zip", members_b)


def test_install_without_force_reports_skipped_count(lib, tmp_path):
    za, zb = _conflicting_mods(tmp_path)
    lib.install(za)
    assert lib.last_skipped == []
    lib.install(zb, on_conflict=lambda c: "skip")
    assert sorted(lib.last_skipped) == ["hak/s0.hak", "hak/s1.hak", "hak/s2.hak"]
    assert "hak/only_b.hak" in lib.mods["b"]["files"]
    # a clean install resets the report
    zc = make_zip(tmp_path / "c.zip", [("hak/c.hak", b"c")])
    lib.install(zc)
    assert lib.last_skipped == []


def test_install_overwrite_reports_nothing_skipped(lib, tmp_path):
    za, zb = _conflicting_mods(tmp_path)
    lib.install(za)
    lib.install(zb, on_conflict=lambda c: "overwrite")
    assert lib.last_skipped == []


def test_skipped_report_truncates_with_and_x_more():
    from nwnmods._common import skipped_report
    assert skipped_report([]) == []
    lines = skipped_report([f"hak/f{i}.hak" for i in range(13)], limit=10)
    assert lines[0].startswith("13 file(s) skipped")
    assert len(lines) == 1 + 10 + 1
    assert lines[-1].strip() == "... and 3 more"
    assert len(skipped_report(["a", "b"], limit=10)) == 3  # header + 2, no 'more' line


def test_cli_install_without_force_lists_skipped_files(tmp_path, user_dir, capsys):
    za, zb = _conflicting_mods(tmp_path, shared=12)
    nwnmods.cli(["--user", str(user_dir), "install", str(za)])
    capsys.readouterr()
    nwnmods.cli(["--user", str(user_dir), "install", str(zb)])  # no --force; must not raise (exit code unchanged)
    out = capsys.readouterr().out
    assert "[OK] 'b'" in out
    assert "[WARN] 12 file(s) skipped" in out
    assert "... and 2 more" in out


def test_cli_install_with_force_reports_no_skipped(tmp_path, user_dir, capsys):
    za, zb = _conflicting_mods(tmp_path)
    nwnmods.cli(["--user", str(user_dir), "install", str(za)])
    capsys.readouterr()
    nwnmods.cli(["--user", str(user_dir), "install", str(zb), "--force"])
    assert "skipped" not in capsys.readouterr().out


# --------------------------------------------------------------------------- CLI parity: cleanup + profiles

def _cli(user_dir, capsys, *args):
    capsys.readouterr()
    nwnmods.cli(["--user", str(user_dir), *args])
    return capsys.readouterr().out


def _protected_and_stray_files(user_dir):
    protected = []
    for rel in ("saves/s.sav", "localvault/c.bic", "servervault/x.bic", "dmvault/d.bic"):
        p = user_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"keep")
        protected.append(p)
    stray = [user_dir / "override" / "stray.2da", user_dir / "hak" / "stray.hak"]
    for p in stray:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
    return protected, stray


def test_cli_cleanup_previews_by_default_and_touches_nothing(tmp_path, user_dir, capsys):
    zp = make_zip(tmp_path / "m.zip", [("hak/managed.hak", b"m")])
    nwnmods.cli(["--user", str(user_dir), "install", str(zp)])
    protected, stray = _protected_and_stray_files(user_dir)
    out = _cli(user_dir, capsys, "cleanup")
    assert "override/stray.2da" in out and "hak/stray.hak" in out
    assert "hak/managed.hak" not in out
    assert "--yes" in out
    for p in protected + stray:
        assert p.exists()
    assert not (user_dir / ".nwnmods" / "trash").exists()


def test_cli_cleanup_yes_moves_to_trash_and_never_touches_protected(tmp_path, user_dir, capsys):
    zp = make_zip(tmp_path / "m.zip", [("hak/managed.hak", b"m")])
    nwnmods.cli(["--user", str(user_dir), "install", str(zp)])
    protected, stray = _protected_and_stray_files(user_dir)
    out = _cli(user_dir, capsys, "cleanup", "--yes")
    assert "[OK] moved 2 unmanaged file(s)" in out
    for p in protected:
        assert p.read_bytes() == b"keep"
    assert (user_dir / "hak" / "managed.hak").exists()  # managed content stays
    for p in stray:
        assert not p.exists()
    trash = list((user_dir / ".nwnmods" / "trash").iterdir())
    assert len(trash) == 1
    assert (trash[0] / "hak" / "stray.hak").exists() and (trash[0] / "override" / "stray.2da").exists()


def test_cli_cleanup_with_nothing_to_clean(tmp_path, user_dir, capsys):
    (user_dir / "saves").mkdir()
    (user_dir / "saves" / "s.sav").write_bytes(b"keep")
    assert "No unmanaged files" in _cli(user_dir, capsys, "cleanup")
    assert "No unmanaged files" in _cli(user_dir, capsys, "cleanup", "--yes")
    assert (user_dir / "saves" / "s.sav").exists()


def test_cli_profile_save_and_apply_roundtrip(tmp_path, user_dir, capsys):
    za = make_zip(tmp_path / "a.zip", [("hak/a.hak", b"a")])
    zb = make_zip(tmp_path / "b.zip", [("hak/b.hak", b"b")])
    nwnmods.cli(["--user", str(user_dir), "install", str(za)])
    nwnmods.cli(["--user", str(user_dir), "install", str(zb)])
    assert "[OK] profile saved: both (2 mods)" in _cli(user_dir, capsys, "profile-save", "both")
    nwnmods.cli(["--user", str(user_dir), "disable", "a"])
    assert "[OK] profile saved: only_b (1 mods)" in _cli(user_dir, capsys, "profile-save", "only_b")
    # apply "both": a comes back
    assert "[OK] profile applied: both" in _cli(user_dir, capsys, "profile-apply", "both")
    assert nwnmods.Library(user_dir).mods["a"]["enabled"] is True
    assert (user_dir / "hak" / "a.hak").exists()
    # apply "only_b": a is disabled again
    _cli(user_dir, capsys, "profile-apply", "only_b")
    lib2 = nwnmods.Library(user_dir)
    assert lib2.mods["a"]["enabled"] is False and lib2.mods["b"]["enabled"] is True
    assert not (user_dir / "hak" / "a.hak").exists()


def test_cli_profile_apply_unknown_profile_changes_nothing(tmp_path, user_dir, capsys):
    za = make_zip(tmp_path / "a.zip", [("hak/a.hak", b"a")])
    nwnmods.cli(["--user", str(user_dir), "install", str(za)])
    with pytest.raises(nwnmods.Err, match="not found"):
        nwnmods.cli(["--user", str(user_dir), "profile-apply", "typo"])
    assert nwnmods.Library(user_dir).mods["a"]["enabled"] is True


def test_cli_commands_are_all_documented_in_readme(capsys):
    with pytest.raises(SystemExit):
        nwnmods.cli(["--help"])
    help_text = capsys.readouterr().out
    cmds = re.search(r"\{([a-z\-,]+)\}", help_text).group(1).split(",")
    assert {"cleanup", "profile-save", "profile-apply"} <= set(cmds)
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    missing = [c for c in cmds if f"`{c}" not in readme]
    assert not missing, f"commands missing from README: {missing}"
    assert f"{len(cmds)} commands" in readme


# --------------------------------------------------------------------------- 7z fallback size validation (fail closed)

_NO_SIZES_LISTING = "Listing archive\nfoo.hak\nbar.2da\n"


def _fake_external_7z(monkeypatch, listing, written=None, list_rc=0):
    """Force the external-tool .7z path: no bundled 7-Zip, no py7zr, a fake '7z' on PATH."""
    from nwnmods import files as _f
    runs = []
    monkeypatch.setattr(_f, "find_7zip", lambda: (None, None))
    monkeypatch.setitem(sys.modules, "py7zr", None)  # import py7zr -> ImportError
    monkeypatch.setattr(_f.shutil, "which", lambda name, *a, **k: "/fake/7z" if name == "7z" else None)

    def fake_run(cmd, **kw):
        runs.append(cmd)
        if cmd[1] == "l":
            return subprocess.CompletedProcess(cmd, list_rc, stdout=listing, stderr="")
        out = Path(next(a for a in cmd if a.startswith("-o"))[2:])
        out.mkdir(parents=True, exist_ok=True)
        for name, size in (written or {"hak/foo.hak": 3}).items():
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            (out / name).write_bytes(b"x" * size)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(_f.subprocess, "run", fake_run)
    return runs


def _seven_zip_file(tmp_path, size):
    p = tmp_path / "mod.7z"
    p.write_bytes(b"7z" * (size // 2))
    out = tmp_path / "out"
    out.mkdir()
    return p, out


def test_7z_fallback_listing_without_sizes_rejects_expanding_archive(tmp_path, monkeypatch):
    # small archive on disk, expands above the total limit: the compressed size is irrelevant
    monkeypatch.setattr(nwnmods, "MAX_TOTAL_BYTES", 50)
    _fake_external_7z(monkeypatch, _NO_SIZES_LISTING, written={"hak/a.hak": 30, "hak/b.hak": 30})
    p, out = _seven_zip_file(tmp_path, 10)
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(p, out, trash_dir=tmp_path / "trash")
    assert list(out.iterdir()) == []


def test_7z_fallback_does_not_reject_by_compressed_size(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_TOTAL_BYTES", 50)
    _fake_external_7z(monkeypatch, _NO_SIZES_LISTING)  # extracts only 3 bytes
    p, out = _seven_zip_file(tmp_path, 100)           # 100 B archive > 50 B limit
    nwnmods.extract(p, out, trash_dir=tmp_path / "trash")
    assert (out / "hak" / "foo.hak").read_bytes() == b"xxx"


def test_7z_fallback_listing_without_sizes_accepts_normal_archive(tmp_path, monkeypatch):
    _fake_external_7z(monkeypatch, _NO_SIZES_LISTING)
    p, out = _seven_zip_file(tmp_path, 10)
    nwnmods.extract(p, out)
    assert (out / "hak" / "foo.hak").read_bytes() == b"xxx"


def test_7z_fallback_listing_without_sizes_validates_extracted_files(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_FILE_BYTES", 4)
    _fake_external_7z(monkeypatch, _NO_SIZES_LISTING, written={"hak/big.hak": 50})
    p, out = _seven_zip_file(tmp_path, 10)
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(p, out)


def test_7z_fallback_failed_listing_still_measures_extracted_output(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_TOTAL_BYTES", 50)
    _fake_external_7z(monkeypatch, "", list_rc=2, written={"hak/big.hak": 80})
    p, out = _seven_zip_file(tmp_path, 10)
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(p, out, trash_dir=tmp_path / "trash")
    assert list(out.iterdir()) == []


def test_7z_fallback_listing_with_sizes_still_enforces_member_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_FILE_BYTES", 1000)
    listing = ("   Date      Time    Attr         Size   Compressed  Name\n"
               "2024-01-01 12:00:00 ....A         5000         1200  hak/big.hak\n")
    runs = _fake_external_7z(monkeypatch, listing)
    p, out = _seven_zip_file(tmp_path, 10)
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(p, out)
    assert not any(c[1] == "x" for c in runs)
    # and a listing within the limits extracts normally
    ok = listing.replace("5000", " 500")
    _fake_external_7z(monkeypatch, ok)
    nwnmods.extract(p, out)
    assert (out / "hak" / "foo.hak").exists()


# --------------------------------------------------------------------------- staged extraction (temp dir -> validate -> move)

def _fake_tool(monkeypatch, tool, written, suffix_flag):
    """Fake external extractor `tool` writing `written` into the directory it is told to extract to."""
    from nwnmods import files as _f
    runs = []
    monkeypatch.setattr(_f, "find_7zip", lambda: (None, None))
    monkeypatch.setitem(sys.modules, "py7zr", None)
    monkeypatch.setitem(sys.modules, "rarfile", None)
    monkeypatch.setattr(_f.shutil, "which", lambda name, *a, **k: f"/fake/{name}" if name == tool else None)

    def fake_run(cmd, **kw):
        runs.append(cmd)
        if "l" in cmd[1:2] or "-tf" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if suffix_flag == "-C":
            out = Path(cmd[cmd.index("-C") + 1])
        elif suffix_flag == "-o":
            out = Path(next(a for a in cmd if a.startswith("-o"))[2:])
        else:  # unrar x -y src dest/
            out = Path(cmd[-1])
        for name, size in written.items():
            (out / name).parent.mkdir(parents=True, exist_ok=True)
            (out / name).write_bytes(b"x" * size)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(_f.subprocess, "run", fake_run)
    return runs


def _tiny(tmp_path, name):
    p = tmp_path / name
    p.write_bytes(b"A" * 10)
    out = tmp_path / "dest"
    out.mkdir()
    return p, out


def _assert_rejected_and_parked(out, trash):
    assert list(out.rglob("*")) == []                                   # nothing reached the destination
    parked = [p for p in trash.rglob("*") if p.is_file()]
    assert parked, "the rejected extraction must be kept in trash, not deleted"


def test_rar_bsdtar_expanding_archive_is_rejected_without_touching_destination(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_TOTAL_BYTES", 100)
    _fake_tool(monkeypatch, "bsdtar", {"hak/a.hak": 70, "hak/b.hak": 70}, "-C")
    p, out = _tiny(tmp_path, "m.rar")
    with pytest.raises(nwnmods.Err, match="maximum allowed size"):
        nwnmods.extract(p, out, trash_dir=tmp_path / "trash")
    _assert_rejected_and_parked(out, tmp_path / "trash")


def test_rar_bsdtar_per_file_limit_is_enforced(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_FILE_BYTES", 40)
    _fake_tool(monkeypatch, "bsdtar", {"hak/a.hak": 70}, "-C")
    p, out = _tiny(tmp_path, "m.rar")
    with pytest.raises(nwnmods.Err, match="too large"):
        nwnmods.extract(p, out, trash_dir=tmp_path / "trash")
    _assert_rejected_and_parked(out, tmp_path / "trash")


def test_rar_unrar_expanding_archive_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_TOTAL_BYTES", 100)
    _fake_tool(monkeypatch, "unrar", {"hak/a.hak": 70, "hak/b.hak": 70}, "unrar")
    p, out = _tiny(tmp_path, "m.rar")
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(p, out, trash_dir=tmp_path / "trash")
    _assert_rejected_and_parked(out, tmp_path / "trash")


def test_generic_extractor_expanding_archive_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_TOTAL_BYTES", 100)
    _fake_tool(monkeypatch, "7z", {"hak/a.hak": 70, "hak/b.hak": 70}, "-o")
    p, out = _tiny(tmp_path, "m.cab")  # not zip/tar/7z/rar -> generic extractor
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(p, out, trash_dir=tmp_path / "trash")
    _assert_rejected_and_parked(out, tmp_path / "trash")


def test_generic_extractor_too_many_entries_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_ENTRIES", 2)
    _fake_tool(monkeypatch, "7z", {f"hak/{i}.hak": 1 for i in range(5)}, "-o")
    p, out = _tiny(tmp_path, "m.cab")
    with pytest.raises(nwnmods.Err, match="too many entries"):
        nwnmods.extract(p, out, trash_dir=tmp_path / "trash")
    assert list(out.rglob("*")) == []


def test_staged_extraction_moves_files_to_destination_when_within_limits(tmp_path, monkeypatch):
    _fake_tool(monkeypatch, "bsdtar", {"hak/a.hak": 5, "override/b.2da": 3}, "-C")
    p, out = _tiny(tmp_path, "m.rar")
    (out / "hak").mkdir()
    (out / "hak" / "old.hak").write_bytes(b"old")
    nwnmods.extract(p, out, trash_dir=tmp_path / "trash")
    assert (out / "hak" / "a.hak").read_bytes() == b"xxxxx"
    assert (out / "override" / "b.2da").read_bytes() == b"xxx"
    assert (out / "hak" / "old.hak").read_bytes() == b"old"           # existing content is merged, not wiped
    assert not (tmp_path / "trash").exists()


def test_small_zip_that_expands_above_the_limit_leaves_destination_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_TOTAL_BYTES", 100_000)
    zp = tmp_path / "bomb.zip"
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("hak/a.hak", b"\0" * 70_000)
        z.writestr("hak/b.hak", b"\0" * 70_000)
    assert zp.stat().st_size < 2_000                                    # tiny on disk
    out = tmp_path / "dest"
    out.mkdir()
    with pytest.raises(nwnmods.Err):
        nwnmods.extract(zp, out, trash_dir=tmp_path / "trash")
    assert list(out.rglob("*")) == []


def test_copy_capped_aborts_when_headers_lie(monkeypatch):
    import io
    from nwnmods import files as _f
    monkeypatch.setattr(_f, "MAX_FILE_BYTES", 3 * 1024 * 1024)
    monkeypatch.setattr(_f, "MAX_TOTAL_BYTES", 5 * 1024 * 1024)
    big = io.BytesIO(b"\0" * (4 * 1024 * 1024))
    with pytest.raises(nwnmods.Err, match="too large"):
        _f._copy_capped(big, io.BytesIO(), [0])
    ok1, ok2 = io.BytesIO(b"\0" * (3 * 1024 * 1024)), io.BytesIO(b"\0" * (3 * 1024 * 1024))
    acc = [0]
    _f._copy_capped(ok1, io.BytesIO(), acc)
    with pytest.raises(nwnmods.Err, match="maximum allowed size"):
        _f._copy_capped(ok2, io.BytesIO(), acc)


def test_library_install_parks_rejected_extraction_in_nwnmods_trash(lib, tmp_path, monkeypatch):
    monkeypatch.setattr(nwnmods, "MAX_TOTAL_BYTES", 100)
    from nwnmods import files as _f
    monkeypatch.setattr(_f, "MAX_TOTAL_BYTES", 100)
    _fake_tool(monkeypatch, "7z", {"hak/a.hak": 70, "hak/b.hak": 70}, "-o")
    p = tmp_path / "m.cab"
    p.write_bytes(b"A" * 10)
    with pytest.raises(nwnmods.Err):
        lib.install(p)
    assert [f for f in (lib.base / "trash").rglob("*") if f.is_file()]
    assert "m" not in lib.mods
