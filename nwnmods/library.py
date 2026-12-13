import json
import re
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from ._common import Err, group_conflicts
from .files import CONTENT_DIRS, _inside, extract, map_path


class Library:
    """Mod registry for a user folder (.nwnmods/manifest.json)."""

    def __init__(self, user):
        self.user = Path(user)
        self.base = self.user / ".nwnmods"
        self.mf = self.base / "manifest.json"
        self.d = {"mods": {}, "profiles": {}, "groups": {}, "active_save_mod": None}
        if self.mf.exists():
            try:
                self.d.update(json.loads(self.mf.read_text(encoding="utf-8")))
            except Exception as e:  # noqa: BLE001
                sys.stderr.write(f"nwnmods: could not read manifest {self.mf}: {e!r}\n")
        self.d.setdefault("groups", {})
        self.last_skipped = []  # files the last install() skipped because they already existed
        self._migrate()
        try:
            self.recover_playtime()
        except Exception:
            pass

    @property
    def mods(self) -> dict:
        return self.d["mods"]

    def save(self):
        self.base.mkdir(parents=True, exist_ok=True)
        tmp = self.mf.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.mf)

    def _new_trash_root(self, prefix):
        safe_prefix = re.sub(r"[^A-Za-z0-9._-]+", "-", str(prefix))[:80].strip(".-") or "recovery"
        root = self.base / "trash"
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        for suffix in range(100):
            candidate = root / f"{safe_prefix}-{stamp}-{suffix}"
            try:
                candidate.mkdir()
                return candidate
            except FileExistsError:
                continue
        raise Err("Could not create a unique recovery folder in .nwnmods/trash/.")

    def owners(self) -> dict:
        return {f: n for n, m in self.mods.items() if m["enabled"] for f in m["files"]}

    PROTECTED_DIRS = {"saves", "localvault", "servervault", "dmvault"}

    def cleanup_preview(self, protect=None) -> list:
        """Return list of (relative_posix_path, size) that cleanup would remove."""
        if protect is None:
            protect = self.PROTECTED_DIRS
        owners = self.owners()
        out = []
        for sub in CONTENT_DIRS:
            if sub in protect:
                continue
            d = self.content_dir(sub)
            if not d.is_dir():
                continue
            for f in d.rglob("*"):
                if f.is_file():
                    key = f.relative_to(self.user).as_posix()
                    if key not in owners:
                        try:
                            out.append((key, f.stat().st_size))
                        except OSError:
                            out.append((key, 0))
        return out

    def cleanup(self, protect=None, to_trash=True) -> dict:
        """Remove unmanaged files. Protects saves/characters by default; moves files to trash for recovery."""
        if protect is None:
            protect = self.PROTECTED_DIRS
        owners = self.owners()
        trash = None
        if to_trash:
            trash = self.base / "trash" / datetime.now().strftime("%Y%m%d-%H%M%S")
            trash.mkdir(parents=True, exist_ok=True)
        count = 0
        removed = []
        for sub in CONTENT_DIRS:
            if sub in protect:
                continue
            d = self.content_dir(sub)
            if not d.is_dir():
                continue
            for f in sorted(d.rglob("*"), reverse=True):
                if f.is_file():
                    key = f.relative_to(self.user).as_posix()
                    if key not in owners:
                        try:
                            if to_trash and trash is not None:
                                dest = trash / key
                                dest.parent.mkdir(parents=True, exist_ok=True)
                                shutil.move(str(f), str(dest))
                            else:
                                f.unlink()
                            count += 1
                            removed.append(key)
                        except OSError:
                            pass
                elif f.is_dir():
                    try:
                        f.rmdir()
                    except OSError:
                        pass
        if trash is not None and count == 0:
            try:
                trash.rmdir()
            except OSError:
                pass
            trash = None
        return {"count": count, "trash": str(trash) if trash else None, "removed": removed}

    def _prune(self, rel: Path):
        p = self.content_path(rel).parent
        while p != self.user and len(p.relative_to(self.user).parts) > 1:
            try:
                p.rmdir()
            except OSError:
                break
            p = p.parent

    def _deploy(self, name, items, action, owners):
        files, stash = [], {}
        journal = []
        try:
            for src, rel in items:
                key, tgt = rel.as_posix(), self.content_path(rel)
                if tgt.exists() or tgt.is_symlink():
                    if action == "skip":
                        continue
                    sp = self.base / "stash" / name / rel
                    sp.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(tgt), str(sp))
                    journal.append(("stash", sp, tgt))
                    stash[key] = owners.get(key)
                tgt.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(tgt))
                journal.append(("deploy", tgt, src))
                files.append(key)
        except Exception:  # noqa: BLE001
            for kind, a, b in reversed(journal):
                try:
                    if kind == "deploy":
                        if a.exists():
                            a.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(a), str(b))
                    else:
                        if a.exists():
                            b.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(a), str(b))
                except OSError:
                    pass
            raise
        return files, stash

    def _conflicts(self, items):
        owners = self.owners()
        return [(r.as_posix(), owners.get(r.as_posix()) or "(existing file)")
                for _, r in items if (self.user / r).exists()]

    def install(self, archive, name=None, lowercase=True, on_conflict=None, source=None, vault_url=None,
                requires=None, author="", version="") -> str:
        archive = Path(archive)
        self.last_skipped = []
        if not archive.exists():
            raise Err(f"No existe: {archive}")
        if not name:
            name = archive.name if archive.is_dir() else re.sub(r"\.(tar\.\w+|\w+)$", "", archive.name)
        if name in self.mods:
            raise Err(f"'{name}' is already installed.")
        if requires is None:
            requires = []
        if not isinstance(requires, (list, tuple)) or len(requires) > 128:
            raise Err("Invalid or oversized mod dependency list.")
        if any(not isinstance(required, str) or not required or len(required) > 80 for required in requires):
            raise Err("Invalid mod dependency name.")
        vault_url = vault_url or ""
        if vault_url:
            from .vault import validate_vault_url
            vault_url = validate_vault_url(vault_url)
            if not urlparse(vault_url).path.startswith("/project/"):
                raise Err("Vault URL must point to a project.")
        elif source:
            try:
                from .vault import validate_vault_url
                possible_url = validate_vault_url(source)
                if urlparse(possible_url).path.startswith("/project/"):
                    vault_url = possible_url
            except Err:
                pass
        if not isinstance(author, str) or len(author) > 512:
            raise Err("Invalid mod author metadata.")
        if not isinstance(version, str) or len(version) > 128:
            raise Err("Invalid mod version metadata.")
        self.user.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            extract(archive, t, self.base / "trash")
            items = []
            for f in sorted(p for p in t.rglob("*") if p.is_file()):
                try:
                    from .config import load_cfg as _lc
                except Exception:
                    import nwnmods as _n
                    _lc = getattr(_n, 'load_cfg', lambda: {})
                _cfg = _lc() if callable(_lc) else {}
                rel = map_path(f.relative_to(t), lowercase,
                               ext_map=_cfg.get('ext_map'),
                               ignore_ext=_cfg.get('ignore_ext'),
                               ignore_names=_cfg.get('ignore_names'))
                if rel:
                    items.append((f, rel))
            if not items:
                raise Err("Archive does not contain anything installable.")
            conflicts = self._conflicts(items)
            action = "overwrite"
            if conflicts:
                action = on_conflict(conflicts) if on_conflict else "skip"
                if action == "cancel":
                    raise Err("Installation canceled.")
            files, stash = self._deploy(name, items, action, self.owners())
            deployed = set(files)
            self.last_skipped = [r.as_posix() for _, r in items if r.as_posix() not in deployed]
        if not files:
            raise Err("Nothing was installed (everything already existed).")
        self.mods[name] = {"files": files, "stash": stash, "enabled": True,
                           "date": datetime.now().isoformat(timespec="seconds"), "source": source or str(archive),
                           "requires": list(requires), "dependents": [], "vault_url": vault_url,
                           "author": author, "version": version}
        try:
            self.save()
        except Exception as e:  # noqa: BLE001
            try:
                self._undeploy(name)
            except Exception:
                pass
            self.mods.pop(name, None)
            raise Err(f"Could not save registry: {e}")
        return name

    def _undeploy(self, name, keep=None):
        m = self.mods[name]
        journal = []
        trash_root = None
        try:
            for key in m["files"]:
                rel = Path(key)
                tgt = self.content_path(rel)
                over = [n for n, o in self.mods.items()
                        if n != name and o["enabled"] and o["stash"].get(key) == name]
                if over:
                    if keep:
                        src = self.base / "stash" / over[0] / rel
                        if src.exists():
                            (keep / rel).parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(src, keep / rel)
                            journal.append(("copy", keep / rel, None))
                    continue
                if tgt.exists():
                    if keep:
                        (keep / rel).parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(tgt), str(keep / rel))
                        journal.append(("move", tgt, keep / rel))
                    else:
                        # destructive: park the file in trash instead of deleting it
                        if trash_root is None:
                            trash_root = self._new_trash_root(f"undeploy-{name}")
                        dest = trash_root / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(tgt), str(dest))
                        journal.append(("move", tgt, dest))
                sp = self.base / "stash" / name / rel
                if key in m["stash"] and sp.exists():
                    tgt.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(sp), str(tgt))
                    journal.append(("move", sp, tgt))
                self._prune(rel)
        except Exception:
            for entry in reversed(journal):
                try:
                    if entry[0] == "move":
                        _, src_fwd, dst_fwd = entry
                        if Path(dst_fwd).exists():
                            Path(src_fwd).parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(dst_fwd), str(src_fwd))
                    else:
                        _, copy_dst, _ = entry
                        if Path(copy_dst).exists():
                            if trash_root is None:
                                trash_root = self._new_trash_root("rollback-copy")
                            dest = trash_root / "copies" / Path(copy_dst).name
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(copy_dst), str(dest))
                except OSError:
                    pass
            raise

    def disable(self, name, force_deps=False):
        m = self._get(name)
        if not m["enabled"]:
            return
        self.check_dependents_for_disable(name, force=force_deps)
        keep = self.base / "disabled" / name
        self._undeploy(name, keep=keep)
        self._relink(name)
        m["enabled"], m["stash"] = False, {}
        try:
            self.save()
        except Exception:
            # rollback: redeploy the files from the disabled folder
            m["enabled"] = True
            items = [(f, f.relative_to(keep)) for f in sorted(keep.rglob("*"))
                     if f.is_file()] if keep.exists() else []
            if items:
                files, stash = self._deploy(name, items, "overwrite", self.owners())
                m.update(files=files, stash=stash)
                shutil.rmtree(keep, ignore_errors=True)
            raise
        shutil.rmtree(self.base / "stash" / name, ignore_errors=True)

    def enable(self, name, on_conflict=None, force_deps=False):
        m = self._get(name)
        if m["enabled"]:
            return
        self.check_deps_for_enable(name, force=force_deps)
        d = self.base / "disabled" / name
        items = [(f, f.relative_to(d)) for f in sorted(d.rglob("*")) if f.is_file()] if d.exists() else []
        if not items:
            raise Err("No stashed files left for this mod.")
        conflicts = self._conflicts(items)
        if conflicts:
            action = on_conflict(conflicts) if on_conflict else "cancel"
            if action != "overwrite":
                raise Err("Activation canceled due to conflicts.")
        prev = {"files": list(m.get("files", [])), "stash": dict(m.get("stash", {}))}
        files, stash = self._deploy(name, items, "overwrite", self.owners())
        m.update(files=files, stash=stash, enabled=True)
        try:
            self.save()
        except Exception:
            try:
                self._undeploy(name, keep=d)
            except Exception:
                pass
            m.update(files=prev["files"], stash=prev["stash"], enabled=False)
            raise
        shutil.rmtree(d, ignore_errors=True)

    def remove(self, name, force_deps=False):
        m = self._get(name)
        snapshot = json.loads(json.dumps(m))
        if m["enabled"]:
            self.check_dependents_for_disable(name, force=force_deps)
            self._undeploy(name)
        self._relink(name)
        trash_root = self._new_trash_root(f"remove-{name}")
        for d in (self.base / "disabled" / name, self.base / "stash" / name):
            if d.exists():
                trash = trash_root / d.name
                try:
                    shutil.move(str(d), str(trash))
                except OSError as e:
                    raise Err(f"Could not move '{d}' to .nwnmods/trash/: {e}") from e
        del self.mods[name]
        try:
            self.save()
        except Exception:
            self.mods[name] = snapshot
            raise

    def _relink(self, name):
        """Another mod Y overwrote files from 'name': Y inherits what 'name' had stashed underneath."""
        m = self.mods[name]
        trash_root = None
        for n, o in self.mods.items():
            if n == name:
                continue
            for k, v in list(o["stash"].items()):
                if v != name:
                    continue
                dst = self.base / "stash" / n / k
                src = self.base / "stash" / name / k
                if k in m["stash"] and src.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(src), str(dst))
                    o["stash"][k] = m["stash"][k]
                else:
                    if dst.exists():
                        if trash_root is None:
                            trash_root = self._new_trash_root(f"relink-{name}")
                        trash = trash_root / "stash" / n / k
                        trash.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(dst), str(trash))
                    del o["stash"][k]

    def _get(self, name):
        if name not in self.mods:
            raise Err(f"'{name}' is not registered.")
        return self.mods[name]


    def _migrate(self):
        for name, m in (self.d.get("mods") or {}).items():
            m.setdefault("requires", [])
            m.setdefault("dependents", [])
            m.setdefault("notes", "")
            m.setdefault("rating", 0)
            m.setdefault("vault_url", "")
            m.setdefault("author", "")
            m.setdefault("version", "")
            m.setdefault("group", "")


    def requires(self, name):
        return list(self.mods[name].get("requires", [])) if name in self.mods else []

    def set_requires(self, name, requires):
        m = self._get(name)
        m["requires"] = [r for r in (requires or []) if r]
        self.save()

    def plan_install(self, mod, **kwargs):
        from .dependencies import plan_install
        return plan_install(self, mod, **kwargs)

    def execute_install_plan(self, plan, **kwargs):
        from .dependencies import execute_plan
        return execute_plan(self, plan, **kwargs)

    def check_updates(self, catalog=None):
        from .updates import check_updates
        return check_updates(self, catalog)

    def update_plan(self, name, update=None, file_url=None):
        from .updates import update_plan
        return update_plan(self, name, update, file_url)

    def execute_update(self, name, plan, **kwargs):
        from .updates import execute_update
        return execute_update(self, name, plan, **kwargs)

    def export_pack(self, name):
        from .packs import export_pack
        return export_pack(self, name)

    def plan_import_pack(self, pack, file_choices=None):
        from .packs import plan_import_pack
        return plan_import_pack(self, pack, file_choices)

    def execute_pack_import(self, plan):
        from .packs import execute_pack_import
        return execute_pack_import(self, plan)

    def dependents(self, name):
        return [n for n, m in self.mods.items() if name in (m.get("requires") or [])]

    def missing_deps(self, name):
        reqs = self.requires(name)
        missing = []
        for r in reqs:
            if r not in self.mods:
                missing.append((r, "missing"))
            elif not self.mods[r].get("enabled", False):
                missing.append((r, "disabled"))
        return missing

    def check_deps_for_enable(self, name, force=False):
        md = self.missing_deps(name)
        if md and not force:
            raise Err("Missing/disabled dependencies for '{}': {}".format(
                name, ", ".join(f"{r} ({s})" for r, s in md)))
        # reverse: others depend on it? only relevant for disable/remove
        return md

    def check_dependents_for_disable(self, name, force=False):
        deps = self.dependents(name)
        active_deps = [d for d in deps if self.mods[d].get("enabled", False)]
        if active_deps and not force:
            raise Err("'{}' is required by active mods: {}".format(name, ", ".join(active_deps)))
        return active_deps


    def original_snapshot_dir(self):
        return self.base / "original"

    def has_original_snapshot(self):
        return self.d.get("original_snapshot", False) and self.original_snapshot_dir().is_dir()

    def create_original_snapshot(self):
        if self.has_original_snapshot():
            return self.original_snapshot_dir()
        d = self.original_snapshot_dir()
        d.mkdir(parents=True, exist_ok=True)
        for sub in CONTENT_DIRS:
            src = self.content_dir(sub)
            if src.is_dir():
                dst = d / sub
                if dst.exists():
                    shutil.rmtree(dst, ignore_errors=True)
                shutil.copytree(src, dst)
        self.d["original_snapshot"] = True
        self.save()
        return d

    def changed_files(self):
        """Return list of (relpath, 'changed'|'new'|'missing') vs original snapshot."""
        if not self.has_original_snapshot():
            return []
        orig = self.original_snapshot_dir()
        res = []
        # current files
        current = set()
        for sub in CONTENT_DIRS:
            d = self.content_dir(sub)
            if d.is_dir():
                for f in d.rglob("*"):
                    if f.is_file():
                        current.add(f.relative_to(self.user).as_posix())
        # original files
        original = set()
        for sub in CONTENT_DIRS:
            d = orig / sub
            if d.is_dir():
                for f in d.rglob("*"):
                    if f.is_file():
                        original.add(f.relative_to(orig).as_posix())
        for rel in sorted(current | original):
            if rel in current and rel not in original:
                res.append((rel, "new"))
            elif rel in original and rel not in current:
                res.append((rel, "missing"))
            elif rel in current and rel in original:
                # compare hash
                import hashlib
                def h(p):
                    return hashlib.sha256(p.read_bytes()).hexdigest()
                try:
                    if h(self.content_path(rel)) != h(orig / rel):
                        res.append((rel, "changed"))
                except OSError:
                    pass
        return res

    def restore_original(self):
        if not self.has_original_snapshot():
            raise Err("No original snapshot available.")
        # trash current content
        trash = self.base / "trash" / ("restore-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        trash.mkdir(parents=True, exist_ok=True)
        for sub in CONTENT_DIRS:
            src = self.content_dir(sub)
            if src.is_dir():
                dst = trash / sub
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
        # restore from snapshot
        orig = self.original_snapshot_dir()
        for sub in CONTENT_DIRS:
            src = orig / sub
            dst = self.content_dir(sub)
            if src.is_dir():
                shutil.copytree(src, dst)
        # clear mods? keep registry but mark? leave as is
        self.save()
        return trash

    def unmanaged_files(self):
        owners = self.owners()
        out = []
        for sub in CONTENT_DIRS:
            d = self.content_dir(sub)
            if not d.is_dir():
                continue
            for f in d.rglob("*"):
                if f.is_file():
                    key = f.relative_to(self.user).as_posix()
                    if key not in owners:
                        out.append(key)
        return out

    def adopt_files(self, name, relpaths, lowercase=True):
        if name in self.mods:
            raise Err(f"'{name}' is already registered.")
        files = [str(r).replace("\\", "/") for r in relpaths]
        self.mods[name] = {"files": files, "stash": {}, "enabled": True,
                           "date": datetime.now().isoformat(timespec="seconds"),
                           "source": "adopted", "requires": [], "notes": "", "rating": 0,
                           "vault_url": "", "author": "", "version": ""}
        self.save()
        return name


    def set_notes(self, name, notes):
        self._get(name)["notes"] = notes or ""
        self.save()

    def set_rating(self, name, rating):
        try:
            r = int(rating)
        except (TypeError, ValueError):
            raise Err("Rating must be an integer.")
        if r < 0 or r > 5:
            raise Err("Rating must be 0-5.")
        self._get(name)["rating"] = r
        self.save()

    def set_meta(self, name, **kwargs):
        m = self._get(name)
        for k in ("notes", "rating", "vault_url", "author", "version"):
            if k in kwargs and kwargs[k] is not None:
                m[k] = kwargs[k]
        self.save()


    def groups(self):
        return dict(self.d.get("groups", {}))

    def create_group(self, name):
        if not name:
            raise Err("Group name required.")
        self.d.setdefault("groups", {})
        if name in self.d["groups"]:
            raise Err(f"Group '{name}' already exists.")
        self.d["groups"][name] = []
        self.save()

    def delete_group(self, name):
        if name not in self.d.get("groups", {}):
            raise Err(f"Group '{name}' not found.")
        for m in self.mods.values():
            if m.get("group") == name:
                m["group"] = ""
        del self.d["groups"][name]
        self.save()

    def add_to_group(self, mod, group):
        if mod not in self.mods:
            raise Err(f"'{mod}' not registered.")
        if group not in self.d.get("groups", {}):
            raise Err(f"Group '{group}' not found.")
        # remove from previous group
        prev = self.mods[mod].get("group")
        if prev and prev in self.d["groups"]:
            if mod in self.d["groups"][prev]:
                self.d["groups"][prev].remove(mod)
        self.mods[mod]["group"] = group
        if mod not in self.d["groups"][group]:
            self.d["groups"][group].append(mod)
        self.save()

    def remove_from_group(self, mod):
        if mod not in self.mods:
            raise Err(f"'{mod}' not registered.")
        prev = self.mods[mod].get("group")
        if prev and prev in self.d.get("groups", {}):
            if mod in self.d["groups"][prev]:
                self.d["groups"][prev].remove(mod)
        self.mods[mod]["group"] = ""
        self.save()

    def group_mods(self, group):
        return list(self.d.get("groups", {}).get(group, []))

    def activate_group(self, group, on_conflict=None):
        if group not in self.d.get("groups", {}):
            raise Err(f"Group '{group}' not found.")
        for name in self.d["groups"][group]:
            if name in self.mods and not self.mods[name].get("enabled"):
                self.enable(name, on_conflict)

    def deactivate_group(self, group):
        if group not in self.d.get("groups", {}):
            raise Err(f"Group '{group}' not found.")
        for name in self.d["groups"][group]:
            if name in self.mods and self.mods[name].get("enabled"):
                self.disable(name)


    def ffmpeg_available(self):
        import shutil as _sh
        cfg = None
        try:
            from .config import load_cfg as _lc
            cfg = _lc()
        except Exception:
            import nwnmods as _n
            cfg = _n.load_cfg() if hasattr(_n, "load_cfg") else {}
        p = (cfg or {}).get("ffmpeg_path")
        if p and Path(p).is_file():
            return p
        return _sh.which("ffmpeg")

    def find_bik_without_wbm(self):
        out = []
        for f in self.user.rglob("*.bik"):
            if f.is_file() and not f.with_suffix(".wbm").exists():
                out.append(f)
        return out

    def convert_bik(self, files=None, ffmpeg=None):
        import subprocess as _sp
        if files is None:
            files = self.find_bik_without_wbm()
        ffmpeg = ffmpeg or self.ffmpeg_available()
        if not ffmpeg:
            raise Err("FFmpeg not found. Install FFmpeg or set ffmpeg_path in config.")
        converted = []
        for bik in files:
            bik = Path(bik)
            wbm = bik.with_suffix(".wbm")
            try:
                _sp.run([ffmpeg, "-y", "-i", str(bik), str(wbm)], check=True,
                        stdout=_sp.DEVNULL, stderr=_sp.DEVNULL)
            except _sp.CalledProcessError:
                raise Err(f"Failed to convert {bik}")
            converted.append(wbm)
        return converted


    def export_mod(self, name, dest):
        m = self._get(name)
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            # metadata
            meta = {
                "name": name,
                "files": m.get("files", []),
                "requires": m.get("requires", []),
                "notes": m.get("notes", ""),
                "rating": m.get("rating", 0),
                "vault_url": m.get("vault_url", ""),
                "author": m.get("author", ""),
                "version": m.get("version", ""),
                "group": m.get("group", ""),
            }
            z.writestr("mod.json", json.dumps(meta, indent=2, ensure_ascii=False))
            for rel in m.get("files", []):
                src = self.content_path(rel)
                if src.is_file():
                    z.write(src, "files/" + rel)
        return dest

    def import_mod(self, zpath, name=None):
        zpath = Path(zpath)
        with zipfile.ZipFile(zpath) as z:
            meta = json.loads(z.read("mod.json").decode("utf-8"))
            mod_name = name or meta.get("name")
            if not mod_name:
                raise Err("Mod name missing in archive.")
            if mod_name in self.mods:
                raise Err(f"'{mod_name}' is already installed.")
            # extract files
            for info in z.infolist():
                if info.filename.startswith("files/"):
                    rel = info.filename[len("files/"):]
                    if not _inside(self.user, rel):
                        raise Err("Archive contains insecure paths.")
            for info in z.infolist():
                if info.filename.startswith("files/"):
                    rel = info.filename[len("files/"):]
                    tgt = self.content_path(rel)
                    tgt.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(info) as srcf, open(tgt, "wb") as dstf:
                        shutil.copyfileobj(srcf, dstf)
            files = meta.get("files", [])
            # ensure files list matches extracted
            if not files:
                files = [i.filename[len("files/"):] for i in z.infolist() if i.filename.startswith("files/") and not i.is_dir()]
            self.mods[mod_name] = {
                "files": files,
                "stash": {},
                "enabled": True,
                "date": datetime.now().isoformat(timespec="seconds"),
                "source": str(zpath),
                "requires": meta.get("requires", []),
                "notes": meta.get("notes", ""),
                "rating": meta.get("rating", 0),
                "vault_url": meta.get("vault_url", ""),
                "author": meta.get("author", ""),
                "version": meta.get("version", ""),
                "group": meta.get("group", ""),
            }
            self.save()
            return mod_name

    def export_profile(self, name, dest):
        if name not in self.d.get("profiles", {}):
            raise Err(f"Profile '{name}' not found.")
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        data = {"profile": name, "mods": self.d["profiles"][name]}
        dest.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        return dest

    def import_profile(self, src, name=None):
        src = Path(src)
        data = json.loads(src.read_text(encoding="utf-8"))
        pname = name or data.get("profile")
        if not pname:
            raise Err("Profile name missing.")
        self.d.setdefault("profiles", {})
        self.d["profiles"][pname] = data.get("mods", [])
        self.save()
        return pname


    def _aliases(self):
        try:
            from .config import load_cfg as _lc
            cfg = _lc()
        except Exception:
            try:
                import nwnmods as _n
                cfg = _n.load_cfg()
            except Exception:
                cfg = {}
        return cfg.get("folder_aliases") or {}

    def content_dir(self, sub):
        a = self._aliases().get(sub)
        return Path(a) if a else (self.user / sub)

    def content_path(self, rel):
        rel = Path(rel)
        parts = rel.parts
        if parts and parts[0] in self._aliases():
            return Path(self._aliases()[parts[0]]) / Path(*parts[1:]) if len(parts) > 1 else Path(self._aliases()[parts[0]])
        return self.user / rel


    def list_characters(self):
        out = []
        d = self.user / "localvault"
        if not d.is_dir():
            return out
        owners = self.owners()
        for f in sorted(d.glob("*.bic")):
            try:
                st = f.stat()
            except OSError:
                continue
            key = f.relative_to(self.user).as_posix()
            out.append({"name": f.stem, "path": str(f), "size": st.st_size,
                        "mtime": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                        "owner": owners.get(key, "(unmanaged)")})
        return out


    def list_portraits(self):
        out = []
        d = self.user / "portraits"
        if not d.is_dir():
            return out
        owners = self.owners()
        for f in sorted(d.rglob("*")):
            if f.is_file():
                key = f.relative_to(self.user).as_posix()
                try:
                    st = f.stat()
                except OSError:
                    continue
                out.append({"name": f.name, "path": str(f), "size": st.st_size,
                            "owner": owners.get(key, "(unmanaged)")})
        return out


    def _playtime_file(self):
        return self.base / "playtime.json"

    def _load_playtime(self):
        try:
            return json.loads(self._playtime_file().read_text(encoding="utf-8"))
        except Exception:
            return {"totals": {}, "pending": None, "sessions": []}

    def _save_playtime(self, data):
        self.base.mkdir(parents=True, exist_ok=True)
        self._playtime_file().write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def recover_playtime(self):
        data = self._load_playtime()
        pending = data.get("pending")
        if pending:
            try:
                start = datetime.fromisoformat(pending["start"])
                dur = (datetime.now() - start).total_seconds()
                if dur < 0:
                    dur = 0
                mod = pending.get("mod") or "(none)"
                data["totals"][mod] = data["totals"].get(mod, 0) + dur
                data.setdefault("sessions", []).append({
                    "mod": mod, "start": pending["start"],
                    "end": datetime.now().isoformat(timespec="seconds"),
                    "duration": dur, "unexpected": True})
            except Exception:
                pass
            data["pending"] = None
            self._save_playtime(data)

    def start_playtime(self, mod=None):
        data = self._load_playtime()
        self.recover_playtime()
        data = self._load_playtime()
        data["pending"] = {"mod": mod or "(none)", "start": datetime.now().isoformat(timespec="seconds")}
        self._save_playtime(data)

    def end_playtime(self):
        data = self._load_playtime()
        pending = data.get("pending")
        if not pending:
            return
        try:
            start = datetime.fromisoformat(pending["start"])
            dur = (datetime.now() - start).total_seconds()
            if dur < 0:
                dur = 0
            mod = pending.get("mod") or "(none)"
            data["totals"][mod] = data["totals"].get(mod, 0) + dur
            data.setdefault("sessions", []).append({
                "mod": mod, "start": pending["start"],
                "end": datetime.now().isoformat(timespec="seconds"),
                "duration": dur, "unexpected": False})
        except Exception:
            pass
        data["pending"] = None
        self._save_playtime(data)

    def playtime_report(self):
        data = self._load_playtime()
        if data.get("pending"):
            self.recover_playtime()
            data = self._load_playtime()
        return data.get("totals", {}), data.get("sessions", [])


    def nwn_log_files(self):
        out = []
        for cand in (self.user, self.user / "logs", self.user / "log"):
            if cand.is_dir():
                for f in cand.glob("*Log*.txt"):
                    out.append(f)
                for f in cand.glob("*.log"):
                    out.append(f)
        # dedupe
        seen = set(); uniq = []
        for f in out:
            if str(f) not in seen:
                seen.add(str(f)); uniq.append(f)
        return uniq

    def nwn_log_errors(self):
        errs = []
        for f in self.nwn_log_files():
            try:
                lines = f.read_text(errors="replace").splitlines()
            except OSError:
                continue
            for ln in lines[-500:]:
                low = ln.lower()
                if "error" in low or "assert" in low or "fatal" in low:
                    errs.append(f"{f.name}: {ln}")
        return errs

    def conflicts_report(self) -> dict:
        seen = {}
        for n, m in self.mods.items():
            if m["enabled"]:
                for f in m["files"]:
                    seen.setdefault(f, []).append(n)
        return {f: ns for f, ns in seen.items() if len(ns) > 1}

    def conflicts_by_mod(self) -> dict:
        """Active mod -> {other active mod: [shared files]} (empty when no conflicts)."""
        return group_conflicts(self.conflicts_report())

    def scan(self, category=None):
        owners, rows = self.owners(), []
        for sub in ([category] if category else CONTENT_DIRS):
            d = self.content_dir(sub)
            if not d.is_dir():
                continue
            for f in sorted(d.rglob("*")):
                if f.is_file():
                    key = f.relative_to(self.user).as_posix()
                    owner = owners.get(key, "(unmanaged/vanilla)")
                    rows.append((sub, key, f.stat().st_size, owner))
        return rows

    def save_profile(self, pname):
        self.d["profiles"][pname] = [n for n, m in self.mods.items() if m["enabled"]]
        self.save()

    def apply_profile(self, pname, on_conflict=None):
        if pname not in self.d["profiles"]:
            raise Err(f"Profile '{pname}' not found.")
        want = set(self.d["profiles"].get(pname, []))
        for n in list(self.mods):
            if n not in want:
                self.disable(n)
        for n in want:
            if n in self.mods:
                self.enable(n, on_conflict)

    def backup(self, folders=("saves", "localvault", "servervault", "dmvault")) -> Path:
        (self.base / "backups").mkdir(parents=True, exist_ok=True)
        dest = self.base / "backups" / f"nwn-backup-{datetime.now():%Y%m%d-%H%M%S}.zip"
        n = 0
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            for sub in folders:
                for f in (self.content_dir(sub)).rglob("*") if (self.content_dir(sub)).is_dir() else []:
                    if f.is_file():
                        z.write(f, f.relative_to(self.user).as_posix())
                        n += 1
        if not n:
            dest.unlink()
            raise Err("No saves or characters to backup.")
        return dest

    def backups(self):
        d = self.base / "backups"
        return sorted(d.glob("*.zip"), reverse=True) if d.is_dir() else []

    def restore(self, zpath):
        with zipfile.ZipFile(zpath) as z:
            for m in z.infolist():
                if not _inside(self.user, m.filename):
                    raise Err("Backup contains insecure paths.")
            z.extractall(self.user)

    # --- NWN:EE start screen (main menu background) ---
    # Since patch 8191 the game reads 'gui_pre_bknd3' from override/ as the
    # start screen image, so that is the file we manage here.

    START_SCREEN_NAME = "gui_pre_bknd3"
    START_SCREEN_EXTS = (".tga", ".dds", ".bmp", ".png")

    def start_screen_path(self) -> Path:
        """Path where the custom start screen lives (override/gui_pre_bknd3.tga)."""
        return self.content_dir("override") / f"{self.START_SCREEN_NAME}.tga"

    def current_start_screen(self):
        """Info about the active start screen file, or None if the game default is in use."""
        ov = self.content_dir("override")
        for ext in self.START_SCREEN_EXTS:
            p = ov / f"{self.START_SCREEN_NAME}{ext}"
            if p.exists():
                try:
                    size = p.stat().st_size
                except OSError:
                    size = 0
                return {"path": str(p), "ext": ext, "size": size}
        return None

    def set_start_screen(self, image_path) -> Path:
        """Install a custom start screen image (converted to .tga).

        Any existing start screen file is parked in .nwnmods/trash/ first,
        so nothing is ever lost. The image is converted before the old file
        is touched, so a bad image cannot leave the game without a screen.
        """
        from PIL import Image
        src = Path(image_path)
        if not src.exists():
            raise Err(f"Image not found: {src}")
        ov = self.content_dir("override")
        ov.mkdir(parents=True, exist_ok=True)
        dst = self.start_screen_path()
        tmp = ov / f".{self.START_SCREEN_NAME}.tmp"
        try:
            img = Image.open(src)
            if img.mode not in ("RGB", "RGBA"):
                img = img.convert("RGBA")
            img.save(tmp, format="TGA")
        except Exception as e:  # noqa: BLE001
            tmp.unlink(missing_ok=True)
            raise Err(f"Could not convert image to TGA: {e}") from e
        existing = self.current_start_screen()
        if existing:
            self._park_start_screen(existing["path"])
        tmp.replace(dst)
        return dst

    def restore_start_screen(self) -> bool:
        """Remove the custom start screen so the game shows its original one again.

        The removed file is parked in .nwnmods/trash/, never deleted outright.
        Returns True if a file was removed.
        """
        removed = False
        ov = self.content_dir("override")
        for ext in self.START_SCREEN_EXTS:
            p = ov / f"{self.START_SCREEN_NAME}{ext}"
            if p.exists():
                self._park_start_screen(str(p))
                removed = True
        return removed

    def _park_start_screen(self, path):
        """Move a start screen file into .nwnmods/trash/ (safe, reversible)."""
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        trash = self.base / "trash" / f"startscreen-{ts}"
        trash.mkdir(parents=True, exist_ok=True)
        target = trash / Path(path).name
        try:
            shutil.move(str(path), str(target))
        except OSError:
            shutil.copy2(str(path), str(target))
            Path(path).unlink(missing_ok=True)

    PARTY_FOLDERS = ("saves", "localvault", "servervault", "dmvault")

    def _save_set_dir(self, mod):
        key = (mod if mod else "_default")
        # sanitize
        key = re.sub(r'[\\/:*?"<>|]+', "-", str(key)).strip() or "_default"
        return self.base / "saves" / key

    def active_save_mod(self):
        return self.d.get("active_save_mod")

    def saves_list(self):
        """Return (rows, active_mod). rows: (folder, relpath, size, owner_mod)."""
        rows = []
        active = self.d.get("active_save_mod")
        for sub in self.PARTY_FOLDERS:
            d = self.content_dir(sub)
            if d.is_dir():
                for f in d.rglob("*"):
                    if f.is_file():
                        try:
                            rows.append((sub, f.relative_to(self.user).as_posix(), f.stat().st_size, active or "(none)"))
                        except OSError:
                            rows.append((sub, f.relative_to(self.user).as_posix(), 0, active or "(none)"))
        saves_root = self.base / "saves"
        if saves_root.is_dir():
            for mod_dir in sorted(saves_root.iterdir()):
                if not mod_dir.is_dir():
                    continue
                mod = mod_dir.name
                if mod == (active if active else "_default"):
                    continue
                label = "(default)" if mod == "_default" else mod
                for sub in self.PARTY_FOLDERS:
                    d = mod_dir / sub
                    if d.is_dir():
                        for f in d.rglob("*"):
                            if f.is_file():
                                try:
                                    rows.append((sub, f.relative_to(mod_dir).as_posix(), f.stat().st_size, label))
                                except OSError:
                                    rows.append((sub, f.relative_to(mod_dir).as_posix(), 0, label))
        return rows, active

    def saves_switch(self, mod):
        active = self.d.get("active_save_mod")
        if active == mod:
            return
        # stash current live saves into active's set
        active_key = active if active else "_default"
        stash_dir = self._save_set_dir(active_key)
        stash_dir.mkdir(parents=True, exist_ok=True)
        for sub in self.PARTY_FOLDERS:
            src = self.content_dir(sub)
            dst = stash_dir / sub
            if src.is_dir():
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    # merge into existing stash
                    for f in src.rglob("*"):
                        if f.is_file():
                            rel = f.relative_to(src)
                            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(f), str(dst / rel))
                    # remove now-empty dirs
                    for f in sorted(src.rglob("*"), reverse=True):
                        if f.is_dir():
                            try:
                                f.rmdir()
                            except OSError:
                                pass
                else:
                    shutil.move(str(src), str(dst))
        # restore target's set
        new_dir = self._save_set_dir(mod)
        for sub in self.PARTY_FOLDERS:
            src = new_dir / sub
            dst = self.content_dir(sub)
            if src.is_dir():
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    # move any leftover into stash of target? should be empty; merge just in case
                    for f in dst.rglob("*"):
                        if f.is_file():
                            rel = f.relative_to(dst)
                            (src / rel).parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(f), str(src / rel))
                    for f in sorted(dst.rglob("*"), reverse=True):
                        if f.is_dir():
                            try:
                                f.rmdir()
                            except OSError:
                                pass
                shutil.move(str(src), str(dst))
        self.d["active_save_mod"] = mod
        self.save()

    def saves_archive(self, mod):
        d = self._save_set_dir(mod)
        if not d.exists():
            raise Err("No saved set for this mod.")
        dest = self.base / "saves_archive" / f"{mod}.zip"
        dest.parent.mkdir(parents=True, exist_ok=True)
        n = 0
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            for f in d.rglob("*"):
                if f.is_file():
                    z.write(f, f.relative_to(d).as_posix())
                    n += 1
        if not n:
            dest.unlink(missing_ok=True)
            raise Err("No files to archive.")
        shutil.rmtree(d, ignore_errors=True)
        return dest

    def saves_restore(self, mod, from_archive=False):
        d = self._save_set_dir(mod)
        if from_archive:
            zp = self.base / "saves_archive" / f"{mod}.zip"
            if not zp.exists():
                raise Err("No archive for this mod.")
            d.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zp) as z:
                for m in z.infolist():
                    if not _inside(d, m.filename):
                        raise Err("Archive contains insecure paths.")
                z.extractall(d)
        if not d.exists():
            raise Err("No saved set for this mod.")
        self.saves_switch(mod)
        return d
