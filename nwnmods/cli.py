import argparse
import sys
from pathlib import Path

from ._common import Err, VERSION, about_text, skipped_report
from .config import load_cfg, save_cfg
from .detection import Game, detect_all, launch, steam_workshop_items
from .erf import hak_conflicts, inspect_module, module_requirements
from .gui import run_gui
from .library import Library
from .packs import execute_pack_import, export_pack, load_pack, plan_import_pack, serialize_pack, write_pack


def pick(args):
    if args.user:
        return Game(args.user, "Custom", "manual", args.user)
    games = detect_all()
    if not games:
        raise Err("Could not find NWN. Use --user DATA_PATH or open the GUI and add the folder.")
    return games[args.game]


def _print_dependency_plan(plan):
    items = plan["items_by_key"]
    print("Dependency plan:")
    for key in plan["order"]:
        item = items[key]
        confidence = item.get("confidence", "none")
        location = item.get("download_url") or item.get("source") or "unavailable"
        print(f"  {item['name']} [{confidence}] — {location}")
    if plan["unresolved"]:
        print("Unresolved:")
        for issue in plan["unresolved"]:
            print(f"  {issue['name']}: {issue['reason']}")
            for candidate in issue["candidates"]:
                print(f"    candidate: {candidate['title']} [{candidate['confidence']}] {candidate['url']}")
    print("Plan is ready." if plan["ready"] else "Plan is incomplete; no installation was performed.")


def _print_pack_plan(plan):
    print(f"Import plan for pack: {plan['pack']['name']}")
    print("Group order: " + (" -> ".join(plan["group_order"]) if plan["group_order"] else "(none)"))
    for profile in plan["profiles"]:
        print(f"  profile {profile['name']}: {len(profile['mods'])} mod(s)")
    for item in plan["already_installed"]:
        print(f"  already installed: {item['name']} ({item['url']})")
    for key in plan["order"]:
        item = plan["items_by_key"][key]
        print(f"  install: {item['name']} [{item.get('confidence', 'exact')}] "
              f"{item.get('file_name') or item.get('download_url') or item.get('source') or ''}")
    for item in plan["items"]:
        if item.get("available_files") and not item.get("download_url"):
            print(f"  choose a file for {item['name']}:")
            for file in item["available_files"]:
                print(f"    {item['url']}={file['url']} ({file['name']})")
    if plan["unresolved"]:
        print("Unresolved:")
        for issue in plan["unresolved"]:
            print(f"  {issue['name']}: {issue['reason']}")
    print("Plan is ready." if plan["ready"] else "Plan is incomplete; no installation was performed.")


def cli(argv):
    ap = argparse.ArgumentParser(prog="nwnmods", description="Mod Manager for Neverwinter Nights")
    ap.add_argument("--version", action="version", version=f"nwnmods {VERSION}")
    ap.add_argument("--game", type=int, default=0, help="index shown by 'detect'")
    ap.add_argument("--user", help="data folder (hak, override, modules...)")
    sp = ap.add_subparsers(dest="cmd")
    sp.add_parser("gui")
    sp.add_parser("detect")
    sp.add_parser("about")
    i = sp.add_parser("install")
    i.add_argument("file")
    i.add_argument("--name")
    i.add_argument("--force", action="store_true", help="overwrite (with backup)")
    i.add_argument("--keep-case", action="store_true")
    i.add_argument("--with-deps", action="store_true", help="preview dependencies before installing")
    i.add_argument("--yes", action="store_true", help="execute the dependency plan")
    i.add_argument("--file-url", help="select a direct Vault project file for dependency installation")
    ins = sp.add_parser("inspect", help="inspect a module's name and hak/TLK requirements")
    ins.add_argument("file", metavar="module.mod")
    hc = sp.add_parser("hak-conflicts", help="show resource conflicts between module haks")
    hc.add_argument("items", nargs="+", metavar="module-or-hak")
    dp = sp.add_parser("deps", help="preview dependencies for a mod, module, or Vault project")
    dp.add_argument("mod")
    ep = sp.add_parser("export-pack", help="export active Vault-linked mods as a shareable JSON pack")
    ep.add_argument("name")
    ep.add_argument("--output", help="write to a new file instead of stdout")
    ip = sp.add_parser("import-pack", help="preview or import a shareable JSON pack")
    ip.add_argument("file")
    ip.add_argument("--yes", action="store_true", help="install the previewed pack")
    ip.add_argument("--file-url", action="append", default=[], metavar="PROJECT_URL=FILE_URL",
                    help="select a direct Vault file for a project with multiple files")
    sp.add_parser("updates", help="list installed Vault projects with newer updates")
    up = sp.add_parser("update", help="preview or install a newer Vault version of an installed mod")
    up.add_argument("name")
    up.add_argument("--yes", action="store_true", help="install the update after preview")
    up.add_argument("--file-url", help="choose a specific direct Vault file")
    up.add_argument("--force", action="store_true", help="overwrite conflicting files with backup")
    for c in ("enable", "disable", "remove"):
        p = sp.add_parser(c)
        p.add_argument("name")
        p.add_argument("--force", action="store_true", help="ignore dependency checks")
    for c in ("list", "conflicts", "backup", "launch"):
        sp.add_parser(c)
    sp.add_parser("restore").add_argument("zip")
    ad = sp.add_parser("adopt")
    ad.add_argument("name")
    ad.add_argument("files", nargs="+")
    sp.add_parser("snapshot")
    sp.add_parser("restore-original")
    sp.add_parser("changed")
    sp.add_parser("unmanaged")
    cu = sp.add_parser("cleanup")
    cu.add_argument("--yes", action="store_true", help="move the unmanaged files to .nwnmods/trash/ (default: preview only)")
    ps = sp.add_parser("profile-save"); ps.add_argument("name")
    pa = sp.add_parser("profile-apply"); pa.add_argument("name")
    sp.add_parser("playtime")
    sp.add_parser("portraits")
    sp.add_parser("chars")
    al = sp.add_parser("alias"); als = al.add_subparsers(dest="alias_cmd")
    als.add_parser("list")
    aset = als.add_parser("set"); aset.add_argument("sub"); aset.add_argument("path")
    arm = als.add_parser("remove"); arm.add_argument("sub")
    ex = sp.add_parser("export"); ex.add_argument("name"); ex.add_argument("dest")
    im = sp.add_parser("import"); im.add_argument("file"); im.add_argument("--name")
    ep = sp.add_parser("export-profile"); ep.add_argument("name"); ep.add_argument("dest")
    ip = sp.add_parser("import-profile"); ip.add_argument("file"); ip.add_argument("--name")
    em = sp.add_parser("extmap"); ems = em.add_subparsers(dest="em_cmd")
    ems.add_parser("show"); ems.add_parser("reset")
    ws = sp.add_parser("workshop"); wsv = ws.add_subparsers(dest="ws_cmd")
    wsv.add_parser("list")
    wi = wsv.add_parser("import"); wi.add_argument("id"); wi.add_argument("--name")
    cb = sp.add_parser("convert-bik"); cb.add_argument("--all", action="store_true")
    gr = sp.add_parser("group")
    gsv = gr.add_subparsers(dest="group_cmd")
    gsv.add_parser("list")
    gc = gsv.add_parser("create"); gc.add_argument("name")
    gd = gsv.add_parser("delete"); gd.add_argument("name")
    ga = gsv.add_parser("add"); ga.add_argument("mod"); ga.add_argument("group")
    grm = gsv.add_parser("remove"); grm.add_argument("mod")
    gac = gsv.add_parser("activate"); gac.add_argument("name")
    gdc = gsv.add_parser("deactivate"); gdc.add_argument("name")
    nt = sp.add_parser("note"); nt.add_argument("name"); nt.add_argument("text", nargs="+")
    rt = sp.add_parser("rate"); rt.add_argument("name"); rt.add_argument("value")
    mt = sp.add_parser("meta"); mt.add_argument("name")
    se = sp.add_parser("search"); se.add_argument("query")
    # saves manager
    sv = sp.add_parser("saves")
    ssv = sv.add_subparsers(dest="saves_cmd")
    ssv.add_parser("list")
    sw = ssv.add_parser("switch")
    sw.add_argument("mod")
    sa = ssv.add_parser("archive")
    sa.add_argument("mod")
    sr = ssv.add_parser("restore")
    sr.add_argument("mod")
    sr.add_argument("--from-archive", action="store_true")
    # NWN start screen (main menu background)
    sscr = sp.add_parser("startscreen")
    sssv = sscr.add_subparsers(dest="ss_cmd")
    sssv.add_parser("status")
    ssss = sssv.add_parser("set")
    ssss.add_argument("image")
    sssv.add_parser("restore")
    # App splash screen
    spl = sp.add_parser("splash")
    spls = spl.add_subparsers(dest="spl_cmd")
    spls.add_parser("status")
    splset = spls.add_parser("set")
    splset.add_argument("image")
    spls.add_parser("off")
    splms = spls.add_parser("ms")
    splms.add_argument("value", type=int)
    a = ap.parse_args(argv)
    if a.cmd == "about":
        print(about_text())
        return
    if a.cmd in (None, "gui"):
        return run_gui(a.user)
    if a.cmd == "detect":
        for n, g in enumerate(detect_all()):
            print(f"[{n}] {g.label}\n     data: {g.user}")
        return
    if a.cmd == "hak-conflicts":
        direct_haks = all(Path(item).suffix.casefold() == ".hak" and Path(item).is_file() for item in a.items)
        if direct_haks:
            user_dir, aliases = None, None
        else:
            g = pick(a)
            user_dir, aliases = g.user, load_cfg().get("folder_aliases")
        result = hak_conflicts(a.items, user_dir, aliases)
        print("HAK resource summary (first listed hak wins):")
        for hak in result["haks"]:
            print(f"{hak['name']}: {hak['resources']} resources, won {hak['conflicts_won']}, "
                  f"shadowed {hak['conflicts_lost']}")
        if result["conflicts"]:
            print("Duplicate resources:")
            for conflict in result["conflicts"]:
                shadowed = ", ".join(conflict["shadowed"])
                print(f"{conflict['resref']} (type {conflict['restype']}): {conflict['winner']} wins; "
                      f"shadowed: {shadowed}")
        else:
            print("No duplicated resources found.")
        return
    if a.cmd == "deps":
        g = pick(a)
        lib = Library(g.user)
        plan = lib.plan_install(a.mod)
        _print_dependency_plan(plan)
        return
    if a.cmd == "updates":
        g = pick(a)
        updates = Library(g.user).check_updates()
        if updates:
            for item in updates:
                print(f"{item['name']}: installed {item['installed_at']}; Vault updated {item['updated']} ({item['url']})")
        else:
            print("No newer Vault versions found.")
        if not updates.complete:
            print(f"Catalog incomplete: {updates.reason or 'some results may be missing.'}")
        return
    if a.cmd == "update":
        g = pick(a)
        lib = Library(g.user)
        plan = lib.update_plan(a.name, file_url=a.file_url)
        print(f"Update preview for {a.name}: Vault updated {plan['updated'] or 'date unavailable'}")
        if not plan["ready"]:
            print(plan["reason"])
            for index, file in enumerate(plan["files"], 1):
                print(f"  {index}. {file['name']} — {file['url']}")
            if a.yes:
                raise Err("Select a direct update file with --file-url before using --yes.")
            return
        print(f"Selected file: {plan['file']['name']} ({plan['file']['url']})")
        print("The installed version will be moved to .nwnmods/trash/ before replacement.")
        if not a.yes:
            print("Preview only; rerun with --yes to install this update.")
            return
        result = lib.execute_update(a.name, plan, lowercase=load_cfg()["lowercase"],
                                    on_conflict=lambda c: "overwrite" if a.force else "skip")
        print(f"[OK] updated {result['name']}; previous files and downloaded archive retained in trash.")
        return
    g = pick(a)
    if a.cmd == "inspect":
        info = inspect_module(a.file)
        requirements = module_requirements(info, g.user, load_cfg().get("folder_aliases"))
        print(f"Module: {info['name']}")
        if requirements:
            print("Module requirements:")
            for requirement in requirements:
                status = "INSTALLED" if requirement["installed"] else "MISSING"
                print(f"{requirement['kind']} {requirement['name']}: {status}")
        else:
            print("No haks or custom TLK required.")
        return
    lib = Library(g.user)
    cfg = load_cfg()
    if a.cmd == "export-pack":
        pack = export_pack(lib, a.name)
        if a.output:
            path = write_pack(pack, a.output)
            print(f"[OK] exported pack: {path}")
        else:
            print(serialize_pack(pack))
        return
    if a.cmd == "import-pack":
        pack = load_pack(a.file)
        file_choices = {}
        for selection in a.file_url:
            if "=" not in selection:
                raise Err("Each --file-url must be PROJECT_URL=FILE_URL.")
            project_url, download_url = selection.split("=", 1)
            if project_url in file_choices:
                raise Err(f"A file choice was provided twice for {project_url}.")
            file_choices[project_url] = download_url
        plan = plan_import_pack(lib, pack, file_choices)
        _print_pack_plan(plan)
        if not a.yes:
            print("Preview only; rerun with --yes to import the pack.")
            return
        if not plan["ready"]:
            raise Err("Pack plan is incomplete; resolve its items before using --yes.")
        result = execute_pack_import(lib, plan)
        print(f"[OK] imported pack {result['pack']}; installed {len(result['installed'])} mod(s).")
        return
    if a.cmd == "install":
        if a.with_deps:
            if a.file_url and not (a.file.startswith("https://") or a.file.startswith("http://")):
                raise Err("--file-url can only be used with a Vault project URL.")
            plan = lib.plan_install(a.file, root_name=a.name, root_file_url=a.file_url)
            _print_dependency_plan(plan)
            if not a.yes:
                print("Preview only; rerun with --with-deps --yes to install.")
                return
            names = lib.execute_install_plan(plan, lowercase=not a.keep_case and cfg["lowercase"],
                                             on_conflict=lambda c: "overwrite" if a.force else "skip")
            print(f"[OK] installed dependency plan: {', '.join(names)}")
            return
        if a.yes or a.file_url:
            raise Err("--yes and --file-url require --with-deps.")
        n = lib.install(a.file, a.name, not a.keep_case and cfg["lowercase"],
                        lambda c: "overwrite" if a.force else "skip")
        print(f"[OK] '{n}': {len(lib.mods[n]['files'])} files")
        rep = skipped_report(lib.last_skipped)
        if rep:
            print(f"[WARN] {rep[0]}")
            for line in rep[1:]:
                print(line)
    elif a.cmd == "list":
        for n, m in lib.mods.items():
            print(f"{'[ON]' if m['enabled'] else '[OFF]'} {n}  ({len(m['files'])} files)")
    elif a.cmd == "enable":
        lib.enable(a.name, lambda c: "overwrite", force_deps=getattr(a, 'force', False))
    elif a.cmd == "disable":
        lib.disable(a.name, force_deps=getattr(a, 'force', False))
    elif a.cmd == "remove":
        lib.remove(a.name, force_deps=getattr(a, 'force', False))
    elif a.cmd == "conflicts":
        grouped = lib.conflicts_by_mod()
        for n in sorted(grouped):
            for other in sorted(grouped[n]):
                files = grouped[n][other]
                print(f"{n} <-> {other} ({len(files)} shared files)")
                for f in files:
                    print(f"    {f}")
        if not grouped:
            print("No conflicts found.")
    elif a.cmd == "backup":
        print(lib.backup())
    elif a.cmd == "restore":
        lib.restore(a.zip)
    elif a.cmd == "adopt":
        n = lib.adopt_files(a.name, a.files)
        print(f"[OK] adopted {n}: {len(lib.mods[n]['files'])} files")
    elif a.cmd == "snapshot":
        d = lib.create_original_snapshot()
        print(f"[OK] snapshot: {d}")
    elif a.cmd == "restore-original":
        t = lib.restore_original()
        print(f"[OK] restored original; previous content in {t}")
    elif a.cmd == "changed":
        for rel, status in lib.changed_files():
            print(f"{status}: {rel}")
    elif a.cmd == "unmanaged":
        for f in lib.unmanaged_files():
            print(f)
    elif a.cmd == "cleanup":
        preview = lib.cleanup_preview()
        if not preview:
            print("No unmanaged files to clean up.")
        elif not a.yes:
            for rel, size in preview:
                print(f"{rel}  {size} B")
            print(f"{len(preview)} unmanaged file(s) would be moved to .nwnmods/trash/ "
                  f"(saves/localvault/servervault/dmvault are never touched). Run again with --yes to move them.")
        else:
            res = lib.cleanup()
            print(f"[OK] moved {res['count']} unmanaged file(s) to {res['trash']}")
    elif a.cmd == "profile-save":
        lib.save_profile(a.name)
        print(f"[OK] profile saved: {a.name} ({len(lib.d['profiles'][a.name])} mods)")
    elif a.cmd == "profile-apply":
        lib.apply_profile(a.name, lambda c: "overwrite")
        print(f"[OK] profile applied: {a.name}")
    elif a.cmd == "note":
        lib.set_notes(a.name, " ".join(a.text))
        print(f"[OK] notes saved for {a.name}")
    elif a.cmd == "rate":
        lib.set_rating(a.name, a.value)
        print(f"[OK] rating saved for {a.name}")
    elif a.cmd == "meta":
        m = lib.mods[a.name]
        print(f"Name: {a.name}")
        print(f"Requires: {m.get('requires')}")
        print(f"Author: {m.get('author')}")
        print(f"Version: {m.get('version')}")
        print(f"Rating: {m.get('rating')}")
        print(f"Vault URL: {m.get('vault_url')}")
        print(f"Notes: {m.get('notes')}")
        print(f"Files: {len(m.get('files', []))}")
    elif a.cmd == "search":
        q = a.query.lower()
        for n, m in lib.mods.items():
            hay = f"{n} {m.get('notes','')} {m.get('author','')} {m.get('vault_url','')}".lower()
            if q in hay:
                print(f"{'[ON]' if m.get('enabled') else '[OFF]'} {n}  (rating {m.get('rating',0)})")
    elif a.cmd == "group":
        gc = getattr(a, "group_cmd", None)
        if gc == "list" or gc is None:
            for name, mods in lib.groups().items():
                print(f"{name}: {len(mods)} mods -> {mods}")
        elif gc == "create":
            lib.create_group(a.name); print(f"[OK] group created: {a.name}")
        elif gc == "delete":
            lib.delete_group(a.name); print(f"[OK] group deleted: {a.name}")
        elif gc == "add":
            lib.add_to_group(a.mod, a.group); print(f"[OK] {a.mod} -> {a.group}")
        elif gc == "remove":
            lib.remove_from_group(a.mod); print(f"[OK] {a.mod} removed from group")
        elif gc == "activate":
            lib.activate_group(a.name); print(f"[OK] activated group {a.name}")
        elif gc == "deactivate":
            lib.deactivate_group(a.name); print(f"[OK] deactivated group {a.name}")
    elif a.cmd == "convert-bik":
        files = lib.find_bik_without_wbm() if a.all else None
        conv = lib.convert_bik(files)
        print(f"[OK] converted {len(conv)} file(s)")
        for c in conv:
            print(f"  {c}")
    elif a.cmd == "workshop":
        wsc = getattr(a, "ws_cmd", None)
        if wsc == "list" or wsc is None:
            for it in steam_workshop_items():
                print(f"{it['id']}  {it['title']}  {it['path']}")
        elif wsc == "import":
            items = [i for i in steam_workshop_items() if i["id"] == a.id]
            if not items:
                raise Err("Workshop item not found.")
            n = lib.install(items[0]["path"], a.name, cfg["lowercase"])
            print(f"[OK] imported workshop item: {n}")
    elif a.cmd == "extmap":
        ec = getattr(a, "em_cmd", None)
        if ec == "reset" or ec is None:
            cfg = load_cfg(); cfg["ext_map"] = None; cfg["ignore_ext"] = None; cfg["ignore_names"] = None
            save_cfg(cfg); print("[OK] mappings reset to defaults")
        else:
            cfg = load_cfg()
            print("ext_map:", cfg.get("ext_map"))
            print("ignore_ext:", cfg.get("ignore_ext"))
            print("ignore_names:", cfg.get("ignore_names"))
    elif a.cmd == "export":
        p = lib.export_mod(a.name, a.dest); print(f"[OK] exported: {p}")
    elif a.cmd == "import":
        n = lib.import_mod(a.file, a.name); print(f"[OK] imported: {n}")
    elif a.cmd == "export-profile":
        p = lib.export_profile(a.name, a.dest); print(f"[OK] exported profile: {p}")
    elif a.cmd == "import-profile":
        n = lib.import_profile(a.file, a.name); print(f"[OK] imported profile: {n}")
    elif a.cmd == "alias":
        ac = getattr(a, "alias_cmd", None)
        cfg = load_cfg()
        cfg.setdefault("folder_aliases", {})
        if ac == "list" or ac is None:
            print(cfg["folder_aliases"])
        elif ac == "set":
            cfg["folder_aliases"][a.sub] = a.path
            save_cfg(cfg); print(f"[OK] alias {a.sub} -> {a.path}")
        elif ac == "remove":
            cfg["folder_aliases"].pop(a.sub, None)
            save_cfg(cfg); print(f"[OK] alias removed: {a.sub}")
    elif a.cmd == "chars":
        for c in lib.list_characters():
            print(f"{c['name']}  {c['size']} B  owner={c['owner']}  {c['mtime']}")
    elif a.cmd == "portraits":
        for pt in lib.list_portraits():
            print(f"{pt['name']}  {pt['size']} B  owner={pt['owner']}")
    elif a.cmd == "playtime":
        totals, sessions = lib.playtime_report()
        for mod, secs in totals.items():
            print(f"{mod}: {secs:.0f} s")
        print(f"Sessions: {len(sessions)}")
    elif a.cmd == "launch":
        if lib is not None:
            lib.start_playtime(lib.active_save_mod())
        proc = launch(g)
        if proc is not None:
            try:
                proc.wait()
            except Exception:
                pass
            if lib is not None:
                lib.end_playtime()
    elif a.cmd == "saves":
        sc = getattr(a, "saves_cmd", None)
        if sc == "list" or sc is None:
            rows, active = lib.saves_list()
            print(f"Active save set: {active or '(none)'}")
            for sub, rel, size, owner in rows:
                print(f"{sub}/{rel}  {size} bytes  [{owner}]")
        elif sc == "switch":
            lib.saves_switch(a.mod)
            print(f"[OK] switched saves to '{a.mod}'")
        elif sc == "archive":
            p = lib.saves_archive(a.mod)
            print(f"[OK] archived: {p}")
        elif sc == "restore":
            lib.saves_restore(a.mod, from_archive=a.from_archive)
            print(f"[OK] restored saves for '{a.mod}'")
    elif a.cmd == "startscreen":
        sc = getattr(a, "ss_cmd", None)
        if sc == "set":
            dst = lib.set_start_screen(a.image)
            print(f"[OK] start screen installed: {dst}")
        elif sc == "restore":
            if lib.restore_start_screen():
                print("[OK] custom start screen removed (kept in .nwnmods/trash/)")
            else:
                print("No custom start screen in use.")
        else:
            cur = lib.current_start_screen()
            if cur:
                print(f"Custom start screen: {cur['path']}  ({cur['size']} bytes)")
            else:
                print("Start screen: game default (no custom image)")
            print(f"Target: {lib.start_screen_path()}")
    elif a.cmd == "splash":
        sc = getattr(a, "spl_cmd", None)
        cfg = load_cfg()
        if sc == "set":
            p = Path(a.image)
            if not p.exists():
                raise Err(f"Image not found: {p}")
            cfg["splash_image"] = str(p)
            cfg["splash_enabled"] = True
            save_cfg(cfg)
            print(f"[OK] splash image set: {p}")
        elif sc == "off":
            cfg["splash_enabled"] = False
            save_cfg(cfg)
            print("[OK] splash disabled")
        elif sc == "ms":
            cfg["splash_ms"] = max(0, a.value)
            save_cfg(cfg)
            print(f"[OK] splash duration: {cfg['splash_ms']} ms")
        else:
            state = "on" if cfg.get("splash_enabled") else "off"
            print(f"Splash: {state}")
            print(f"Image: {cfg.get('splash_image') or '(none)'}")
            print(f"Duration: {cfg.get('splash_ms', 2000)} ms")


def main(argv=None):
    try:
        from .files import setup_7zip
        setup_7zip()
        return cli(sys.argv[1:] if argv is None else argv)
    except Err as e:
        sys.exit(f"Error: {e}")