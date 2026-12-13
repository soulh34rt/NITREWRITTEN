import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse

from ._common import Err, MAX_ENTRIES, MAX_FILE_BYTES, MAX_NAME_LEN, MAX_TOTAL_BYTES, SYS, UA


KNOWN = {"hak", "tlk", "modules", "override", "nwm", "erf", "portraits", "music", "ambient", "movies",
         "saves", "localvault", "servervault", "dmvault", "campaigns", "database", "streamwaves"}
LOWER_DIRS = {"hak", "tlk", "override", "portraits", "music", "ambient"}
DEST = {".hak": "hak", ".tlk": "tlk", ".mod": "modules", ".nwm": "nwm", ".erf": "erf",
        ".bic": "localvault", ".nwnmod": "modules"}
IGNORE_EXT = {".txt", ".md", ".rtf", ".pdf", ".html", ".htm", ".url", ".doc", ".docx", ".nfo",
              ".lnk", ".db", ".jpg", ".jpeg", ".gif"}
IGNORE_NAMES = {"thumbs.db", ".ds_store", "readme", "license", "desktop.ini"}
CONTENT_DIRS = ["hak", "tlk", "modules", "override", "nwm", "erf", "portraits", "music", "ambient",
                "campaigns", "saves", "localvault", "servervault"]


def map_path(rel: Path, lowercase: bool, ext_map=None, ignore_ext=None, ignore_names=None):
    parts = list(rel.parts)
    name = parts[-1]
    ext = Path(name).suffix.lower()
    _ignore_names = set((ignore_names if ignore_names is not None else IGNORE_NAMES))
    _ignore_ext = set((ignore_ext if ignore_ext is not None else IGNORE_EXT))
    if (name.lower() in _ignore_names or ext in _ignore_ext or name.startswith("._")
            or any(p.startswith("__MACOSX") for p in parts)):
        return None
    for i, p in enumerate(parts[:-1]):
        if p.lower() in KNOWN:
            sub = [p.lower()] + parts[i + 1:]
            if lowercase and sub[0] in LOWER_DIRS:
                sub = [sub[0]] + [x.lower() for x in sub[1:]]
            return Path(*sub)
    _ext_map = ext_map if ext_map is not None else DEST
    sub = _ext_map.get(ext)
    if sub is None:
        stem = Path(name).stem.lower()
        sub = "portraits" if stem.startswith("po_") and ext in (".tga", ".dds", ".png") else "override"
    if lowercase and sub in LOWER_DIRS:
        name = name.lower()
    return Path(sub) / name


def _safe_member_name(name: str) -> str:
    """Reject absolute / traversal / NUL / overly long member names."""
    if not name or "\x00" in name:
        raise Err("Archive contains insecure paths.")
    name = name.replace("\\", "/")
    if name.startswith("/") or name.startswith("../") or "/../" in name or name.endswith("/.."):
        raise Err("Archive contains insecure paths.")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise Err("Archive contains insecure paths.")
    if len(name) > MAX_NAME_LEN * 4:
        raise Err("Archive member name too long.")
    return name


def _inside(out: Path, name: str) -> bool:
    try:
        _safe_member_name(name)
    except Err:
        return False
    try:
        dest = out / name
    except Exception:
        return False
    try:
        dest.relative_to(out)
        return True
    except ValueError:
        return False


def _check_total(total: int):
    if total > MAX_TOTAL_BYTES:
        raise Err("Archive exceeds maximum allowed size.")


def _parse_size(size_str: str) -> int:
    """Parse a size string like '1,234,567' or '1 234 567' into an integer."""
    cleaned = size_str.replace(",", "").replace(" ", "").replace(".", "")
    try:
        return int(cleaned)
    except ValueError:
        return 0


def _copy_capped(srcf, dstf, acc):
    """Copy a stream while counting; abort as soon as the per-file or accumulated limit is exceeded.

    `acc` is a one-element list holding the bytes written so far by the whole extraction.
    """
    written = 0
    while True:
        chunk = srcf.read(1024 * 1024)
        if not chunk:
            return
        written += len(chunk)
        acc[0] += len(chunk)
        if written > MAX_FILE_BYTES:
            raise Err("Archive member too large.")
        _check_total(acc[0])
        dstf.write(chunk)


def _check_extracted_sizes(out: Path):
    """Validate what an extractor actually wrote: entry count, per-file and accumulated size."""
    total = 0
    count = 0
    for p in Path(out).rglob("*"):
        if p.is_symlink() or not p.is_file():
            continue
        count += 1
        if count > MAX_ENTRIES:
            raise Err("Archive has too many entries.")
        size = p.stat().st_size
        if size > MAX_FILE_BYTES:
            raise Err("Archive member too large.")
        total += size
        _check_total(total)


def _validate_7z_list_output(output: str, src=None) -> bool:
    """Validate archive sizes from 7z 'l' (list) command output.

    Returns True when member sizes were found and validated. Returns False when the listing carries
    no sizes (e.g. bsdtar); the extracted files are then validated in the staging directory
    (see extract()).
    """
    total = 0
    count = 0
    for line in output.splitlines():
        # 7z list output has lines like:
        # Date       Time    Attr         Size   Compressed  Name
        # ------------------- ----- ------------ ------------  ------------------------
        # 2024-01-01 12:00:00 ....A      1234567      1234567  file.hak
        # ------------------- ----- ------------ ------------  ------------------------
        #                              10 files  123456789      98765432
        parts = line.split()
        if len(parts) >= 5:
            # Try to find the size field (usually the 4th column)
            for i, part in enumerate(parts):
                if part.isdigit() or (part.replace(",", "").isdigit()):
                    size = _parse_size(part)
                    if size > 0 and size < 10**12:  # reasonable file size
                        if size > MAX_FILE_BYTES:
                            raise Err("Archive member too large.")
                        total += size
                        _check_total(total)
                        count += 1
                        break
    return count > 0


def _validate_rar_list_output(output: str, tool: str):
    """Validate archive sizes from unrar 'l' or bsdtar '-tf' command output."""
    total = 0
    count = 0
    for line in output.splitlines():
        if tool == "unrar":
            # unrar l output: Date      Time    Attr          Size   CompRatio  Name
            # 2024-01-01 12:00:00     D                   0            0%  folder/
            # 2024-01-01 12:00:00             1234567       12.34%  file.hak
            parts = line.split()
            if len(parts) >= 5:
                for part in parts:
                    if part.isdigit() or (part.replace(",", "").isdigit()):
                        size = _parse_size(part)
                        if size > 0 and size < 10**12:
                            if size > MAX_FILE_BYTES:
                                raise Err("Archive member too large.")
                            total += size
                            _check_total(total)
                            count += 1
                            break
        else:
            # bsdtar -tf just lists names, no size info
            pass


def _strip_symlinks(root: Path):
    """Remove any symlink created during extraction (defense in depth)."""
    for p in list(root.rglob("*")):
        if p.is_symlink():
            try:
                p.unlink()
            except OSError:
                raise Err("Archive contains symlink entries.")



def _sevenzip_candidates():
    base = None
    try:
        import sys as _s
        if getattr(_s, "frozen", False) and hasattr(_s, "_MEIPASS"):
            base = Path(_s._MEIPASS) / "tools"
        else:
            here = Path(__file__).parent
            for cand in (here / "resources" / "tools", here.parent / "resources" / "tools"):
                if cand.is_dir():
                    base = cand
                    break
            base = base or (here / "resources" / "tools")
    except Exception:
        base = Path("resources/tools")
    sysname = platform.system()
    machine = platform.machine().lower()
    cands = []
    if sysname == "Windows":
        if base:
            cands.append((base / "windows" / "7za.exe", "included"))
        cands += [(Path(r"C:\Program Files\7-Zip\7z.exe"), "system"),
                  (Path(r"C:\Program Files (x86)\7-Zip\7z.exe"), "system")]
    elif sysname == "Darwin":
        if base:
            cands.append((base / "macos" / "7zz", "included"))
    else:
        if base:
            if "arm" in machine or "aarch64" in machine:
                cands.append((base / "linux-arm64" / "7zz", "included"))
            else:
                cands.append((base / "linux-x64" / "7zz", "included"))
    # PATH
    for name in ("7z", "7zz", "7za"):
        w = shutil.which(name)
        if w:
            cands.append((Path(w), "path"))
    # fallback extractors
    for name in ("unrar", "unar", "bsdtar"):
        w = shutil.which(name)
        if w:
            cands.append((Path(w), "fallback:" + name))
    return cands

_SEVENZIP_PATH = None
_SEVENZIP_SOURCE = None

def find_7zip():
    global _SEVENZIP_PATH, _SEVENZIP_SOURCE
    if _SEVENZIP_PATH is not None:
        return _SEVENZIP_PATH, _SEVENZIP_SOURCE
    for p, src in _sevenzip_candidates():
        if p and Path(p).is_file():
            try:
                if platform.system() != 'Windows':
                    os.chmod(p, 0o755)
            except Exception:
                pass
            _SEVENZIP_PATH = str(p)
            _SEVENZIP_SOURCE = src
            return _SEVENZIP_PATH, _SEVENZIP_SOURCE
    return None, None

def setup_7zip():
    p, src = find_7zip()
    try:
        import rarfile
        if p:
            rarfile.SEVENZIP_TOOL = p
            try:
                rarfile.tool_setup(force=True)
            except Exception:
                pass
    except Exception:
        pass
    return p, src

def sevenzip_version():
    p, src = find_7zip()
    if not p:
        return None
    try:
        r = subprocess.run([p, "i"], capture_output=True, text=True, timeout=10)
        for ln in (r.stdout or "").splitlines():
            if "7-Zip" in ln:
                return ln.strip()
    except Exception:
        pass
    return src

def sevenzip_extract(archive, out):
    p, src = find_7zip()
    if not p:
        raise Err("No se pudo extraer el archivo: falta 7-Zip.")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    creationflags = 0
    if platform.system() == "Windows":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.run([p, "x", "-y", f"-o{out}", str(archive)],
                      check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                      creationflags=creationflags)
    except subprocess.CalledProcessError:
        raise Err("No se pudo extraer el archivo: falta 7-Zip.")
    # post-validate
    for fp in out.rglob("*"):
        if fp.is_symlink():
            raise Err("Archive contains symlink entries.")
    return True



def validate_members(src):
    """Pre-validate archive members before handing the file to 7-Zip."""
    try:
        if zipfile.is_zipfile(src):
            with zipfile.ZipFile(src) as z:
                infos = z.infolist()
                if len(infos) > MAX_ENTRIES:
                    raise Err("Archive has too many entries.")
                total = 0
                for m in infos:
                    _safe_member_name(m.filename)
                    if m.file_size > MAX_FILE_BYTES:
                        raise Err("Archive member too large.")
                    total += m.file_size
                    _check_total(total)
                    mode = (m.external_attr >> 16) & 0xFFFF
                    if (mode & 0xF000) == 0xA000:
                        raise Err("Archive contains symlink entries.")
            return
        if tarfile.is_tarfile(src):
            with tarfile.open(src) as t:
                members = t.getmembers()
                if len(members) > MAX_ENTRIES:
                    raise Err("Archive has too many entries.")
                total = 0
                for m in members:
                    _safe_member_name(m.name)
                    if m.isfile():
                        if m.size > MAX_FILE_BYTES:
                            raise Err("Archive member too large.")
                        total += m.size
                        _check_total(total)
                    if m.issym() or m.islnk() or m.isdev() or m.ischr() or m.isblk() or m.isfifo():
                        raise Err("Archive contains unsafe entry types.")
            return
        if src.suffix.lower() == ".7z":
            try:
                import py7zr  # type: ignore
                with py7zr.SevenZipFile(src) as z:
                    names = z.getnames()
                    if len(names) > MAX_ENTRIES:
                        raise Err("Archive has too many entries.")
                    for n in names:
                        _safe_member_name(n)
            except ImportError:
                pass
            return
        if src.suffix.lower() == ".rar":
            try:
                import rarfile  # type: ignore
                with rarfile.RarFile(src) as rf:
                    infos = rf.infolist()
                    if len(infos) > MAX_ENTRIES:
                        raise Err("Archive has too many entries.")
                    total = 0
                    for m in infos:
                        _safe_member_name(m.filename)
                        if m.file_size > MAX_FILE_BYTES:
                            raise Err("Archive member too large.")
                        total += m.file_size
                        _check_total(total)
            except ImportError:
                pass
            return
    except Err:
        raise
    except Exception:
        # Unknown/corrupt container: let 7-Zip produce the real error.
        return


def _is_plain_file(src: Path) -> bool:
    return src.suffix.lower() in DEST or src.suffix.lower() in {".2da", ".nss", ".ncs", ".tga", ".dds", ".mdl"}


def _park_in_trash(path: Path, trash_dir=None):
    """Move a rejected extraction directory into the trash (never deleted outright)."""
    path = Path(path)
    if not path.exists():
        return None
    trash = Path(trash_dir) if trash_dir else Path(tempfile.gettempdir()) / "nwnmods-trash"
    dest = trash / f"extract-{datetime.now():%Y%m%d-%H%M%S}-{path.name}"
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(dest))
    except OSError:
        return None
    return dest


def _merge_move(src_dir: Path, dst_dir: Path):
    """Move the contents of src_dir into dst_dir (merging directories, replacing same-named files)."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    for child in sorted(src_dir.iterdir()):
        dest = dst_dir / child.name
        if child.is_dir() and not child.is_symlink():
            if dest.exists() and not dest.is_dir():
                raise Err(f"Cannot extract '{child.name}': a file with that name already exists.")
            _merge_move(child, dest)
        else:
            if dest.is_dir():
                raise Err(f"Cannot extract '{child.name}': a folder with that name already exists.")
            if dest.exists():
                dest.unlink()
            shutil.move(str(child), str(dest))


def extract(src: Path, out: Path, trash_dir=None):
    """Extract an archive into `out`.

    Archives are first extracted into a temporary staging directory whose entry count, per-file and
    accumulated size are measured. If any limit is exceeded (or the extractor fails) the staging
    directory is moved to `trash_dir` and nothing reaches `out`; only when everything passes are the
    files moved to the final destination.
    """
    src, out = Path(src), Path(out)
    if src.is_dir() or _is_plain_file(src):
        return _extract_raw(src, out)
    staging = Path(tempfile.mkdtemp(prefix="nwnmods-extract-"))
    try:
        _extract_raw(src, staging)
        _strip_symlinks(staging)
        _check_extracted_sizes(staging)
    except BaseException:
        _park_in_trash(staging, trash_dir)
        raise
    try:
        _merge_move(staging, out)
    finally:
        shutil.rmtree(staging, ignore_errors=True)  # only emptied/leftover staging; content already moved


def _extract_raw(src: Path, out: Path):
    if src.is_dir():
        shutil.copytree(src, out, dirs_exist_ok=True)
        return
    # single known file types
    if _is_plain_file(src):
        if src.stat().st_size > MAX_FILE_BYTES:
            raise Err("File too large.")
        shutil.copy2(src, out / src.name)
        return
    # Prefer bundled/system 7-Zip when available
    try:
        _p, _src = find_7zip()
    except Exception:
        _p, _src = None, None
    if _p:
        try:
            validate_members(src)
            sevenzip_extract(src, out)
            return
        except Err:
            raise
        except Exception as _e:
            raise Err(f"No se pudo extraer el archivo: {_e}")

    if zipfile.is_zipfile(src):
        with zipfile.ZipFile(src) as z:
            infos = z.infolist()
            if len(infos) > MAX_ENTRIES:
                raise Err("Archive has too many entries.")
            total = 0
            acc = [0]
            for m in infos:
                _safe_member_name(m.filename)
                if m.file_size > MAX_FILE_BYTES:
                    raise Err("Archive member too large.")
                total += m.file_size
                _check_total(total)
                mode = (m.external_attr >> 16) & 0xFFFF
                if (mode & 0xF000) == 0xA000:
                    raise Err("Archive contains symlink entries.")
            for m in infos:
                if m.is_dir():
                    target = out / _safe_member_name(m.filename)
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target = out / _safe_member_name(m.filename)
                if not _inside(out, m.filename):
                    raise Err("Archive contains insecure paths.")
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(m) as srcf, open(target, "wb") as dstf:
                    _copy_capped(srcf, dstf, acc)
        _strip_symlinks(out)
        return

    if tarfile.is_tarfile(src):
        with tarfile.open(src) as t:
            members = t.getmembers()
            if len(members) > MAX_ENTRIES:
                raise Err("Archive has too many entries.")
            total = 0
            for m in members:
                _safe_member_name(m.name)
                if m.isfile():
                    if m.size > MAX_FILE_BYTES:
                        raise Err("Archive member too large.")
                    total += m.size
                    _check_total(total)
                if m.issym() or m.islnk() or m.isdev() or m.ischr() or m.isblk() or m.isfifo():
                    raise Err("Archive contains unsafe entry types.")
            acc = [0]
            try:
                t.extractall(out, filter="data")
            except TypeError:
                for m in members:
                    if m.isdir():
                        (out / _safe_member_name(m.name)).mkdir(parents=True, exist_ok=True)
                        continue
                    if not m.isfile():
                        continue
                    target = out / _safe_member_name(m.name)
                    if not _inside(out, m.name):
                        raise Err("Archive contains insecure paths.")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with t.extractfile(m) as srcf, open(target, "wb") as dstf:  # type: ignore
                        _copy_capped(srcf, dstf, acc)
        _strip_symlinks(out)
        return

    if src.suffix.lower() == ".7z":
        try:
            import py7zr  # type: ignore
            with py7zr.SevenZipFile(src) as z:
                names = z.getnames()
                if len(names) > MAX_ENTRIES:
                    raise Err("Archive has too many entries.")
                for n in names:
                    _safe_member_name(n)
                z.extractall(out)
            _strip_symlinks(out)
            return
        except ImportError:
            pass
        tools = ["7z", "7zz", "7za", "7zr", "innounp", "unzip", "bsdtar"]
        if SYS == "Windows":
            for pf in ("ProgramFiles", "ProgramFiles(x86)"):
                if os.environ.get(pf):
                    tools.append(str(Path(os.environ[pf]) / "7-Zip/7z.exe"))
        for tool in tools:
            if shutil.which(tool) or Path(tool).is_file():
                # Pre-extraction size validation via "l" (list) command
                listed = False
                try:
                    result = subprocess.run(
                        [tool, "l", str(src)],
                        capture_output=True, text=True, timeout=30
                    )
                    if result.returncode == 0:
                        listed = _validate_7z_list_output(result.stdout, src)
                except (subprocess.TimeoutExpired, OSError):
                    pass  # listing unavailable: fail closed below
                # `listed` False: no reliable member sizes; the staging directory is measured after extracting
                subprocess.run([tool, "x", "-y", f"-o{out}", str(src)], check=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                _strip_symlinks(out)
                for p in out.rglob("*"):
                    try:
                        p.relative_to(out)
                    except ValueError:
                        raise Err("Archive contains insecure paths.")
                return
        raise Err("Could not open .7z archive. Install 7-Zip (7z) or py7zr.")

    if src.suffix.lower() == ".rar":
        try:
            import rarfile  # type: ignore
            with rarfile.RarFile(src) as rf:
                infos = rf.infolist()
                if len(infos) > MAX_ENTRIES:
                    raise Err("Archive has too many entries.")
                total = 0
                for m in infos:
                    _safe_member_name(m.filename)
                    if m.file_size > MAX_FILE_BYTES:
                        raise Err("Archive member too large.")
                    total += m.file_size
                    _check_total(total)
                rf.extractall(out)
            _strip_symlinks(out)
            return
        except ImportError:
            pass
        # Pre-extraction size validation for external tools
        for list_cmd in (["unrar", "l", str(src)], ["bsdtar", "-tf", str(src)]):
            if shutil.which(list_cmd[0]):
                try:
                    result = subprocess.run(
                        list_cmd, capture_output=True, text=True, timeout=30
                    )
                    if result.returncode == 0:
                        _validate_rar_list_output(result.stdout, list_cmd[0])
                    break
                except (subprocess.TimeoutExpired, OSError):
                    pass
        for cmd in (["unrar", "x", "-y", str(src), str(out) + os.sep],
                    ["bsdtar", "-xf", str(src), "-C", str(out)]):
            if shutil.which(cmd[0]):
                subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                _strip_symlinks(out)
                return
        raise Err("Could not open .rar archive. Install unrar/bsdtar or rarfile.")

    tools = ["7z", "7zz", "7za", "7zr", "innounp", "unzip", "bsdtar"]
    if SYS == "Windows":
        for pf in ("ProgramFiles", "ProgramFiles(x86)"):
            if os.environ.get(pf):
                tools.append(str(Path(os.environ[pf]) / "7-Zip/7z.exe"))
    for tool in tools:
        if shutil.which(tool) or Path(tool).is_file():
            subprocess.run([tool, "x", "-y", f"-o{out}", str(src)], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            _strip_symlinks(out)
            return
    raise Err("Could not open archive. For .7z/.rar install 7-Zip (7z) or py7zr.")


def _safe_filename(name: str, fallback: str = "download.zip") -> str:
    name = (name or "").strip()
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "-", name).strip(". ")
    if not name or name.lower().endswith((".php", ".html", ".htm")):
        name = fallback
    if len(name) > MAX_NAME_LEN:
        stem, ext = os.path.splitext(name)
        name = stem[: MAX_NAME_LEN - len(ext)] + ext
    return name or fallback


def download(url: str, dest_dir: Path, referer=None, fallback=None, max_bytes=MAX_TOTAL_BYTES) -> Path:
    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=90) as r:
            ct = r.headers.get("Content-Type", "").lower()
            if ct.startswith("text/html"):
                raise Err("The site did not return a file (check your connection or login).")
            name = None
            m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', r.headers.get("Content-Disposition", ""))
            if m:
                name = unquote(m.group(1))
            name = name or unquote(Path(urlparse(r.geturl()).path).name)
            name = _safe_filename(name, fallback or "download.zip")
            dest = dest_dir / name
            total = 0
            with open(dest, "wb") as f:
                while True:
                    chunk = r.read(64 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        f.close()
                        try:
                            dest.unlink(missing_ok=True)
                        except OSError:
                            pass
                        raise Err("Download exceeds maximum allowed size.")
                    f.write(chunk)
            if total == 0:
                try:
                    dest.unlink(missing_ok=True)
                except OSError:
                    pass
                raise Err("Downloaded file is empty.")
            return dest
    except Err:
        raise
    except Exception as e:  # noqa: BLE001
        raise Err(f"Download failed: {e}")


def fetch_bytes(url: str, timeout=30, max_bytes=MAX_TOTAL_BYTES) -> bytes:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=timeout) as r:
            data = r.read(max_bytes + 1)
            if len(data) > max_bytes:
                raise Err("Response too large.")
            return data
    except Err:
        raise
    except Exception as e:  # noqa: BLE001
        raise Err(f"Request failed: {e}")
