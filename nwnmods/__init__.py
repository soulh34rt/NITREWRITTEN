"""Public API for the NITREWRITTEN mod manager."""

from pathlib import Path

from . import config as _config
from . import files as _files
from ._common import (APP, AUTHOR, Err, MAX_ENTRIES, MAX_FILE_BYTES, MAX_NAME_LEN, MAX_TOTAL_BYTES, REPO_URL,
                      STATE_COLORS, STATE_LABELS, STATE_SYMBOLS, STEAM_APPID_EE, SYS, UA, VERSION,
                      about_text, conflict_partners, group_conflicts, mod_state)
from .cli import cli, main, pick
from .detection import (Game, classify, detect_all, documents_dir, ee_user_dir, launch, launch_preferred, open_path,
                        other_bases, safe_dirs, select_game, steam_libraries, steam_workshop_items)
from .dependencies import execute_plan, plan_install
from .files import (CONTENT_DIRS, DEST, IGNORE_EXT, IGNORE_NAMES, KNOWN, LOWER_DIRS, _inside, _safe_filename,
                    _safe_member_name, _strip_symlinks, download, extract, fetch_bytes, map_path, setup_7zip)
from .erf import ErfArchive, ErfResource, hak_conflicts, inspect_module, module_requirements
from .gui import run_gui
from .library import Library
from .packs import (execute_pack_import, export_pack, load_pack, plan_import_pack, serialize_pack, validate_pack,
                    write_pack)
from .vault import (FIELD_LABELS, VAULT, VAULT_CACHE_DEFAULT_MB, VAULT_GAMES, VAULT_TTL, _Blocks, _CatalogParser,
                    _vault_cache_name, http_get, parse_catalog, parse_project, vault_cache_clear, vault_cache_dir,
                    vault_cache_get, vault_cache_put, vault_cache_size, vault_catalog)
from .updates import check_updates, execute_update, update_plan


CFG = _config.CFG


def cfg_dir():
    return _config.cfg_dir()


def load_cfg():
    original = _config.CFG
    _config.CFG = Path(CFG)
    try:
        return _config.load_cfg()
    finally:
        _config.CFG = original


def save_cfg(c):
    original = _config.CFG
    _config.CFG = Path(CFG)
    try:
        return _config.save_cfg(c)
    finally:
        _config.CFG = original


def _sync_file_limits():
    _files.MAX_ENTRIES = MAX_ENTRIES
    _files.MAX_FILE_BYTES = MAX_FILE_BYTES
    _files.MAX_NAME_LEN = MAX_NAME_LEN
    _files.MAX_TOTAL_BYTES = MAX_TOTAL_BYTES


def extract(src, out, trash_dir=None):
    original = (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES)
    _sync_file_limits()
    try:
        return _files.extract(src, out, trash_dir)
    finally:
        (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES) = original


def _check_total(total):
    original = (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES)
    _sync_file_limits()
    try:
        return _files._check_total(total)
    finally:
        (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES) = original


def _inside(out, name):
    return _files._inside(out, name)


def _safe_member_name(name):
    original = (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES)
    _sync_file_limits()
    try:
        return _files._safe_member_name(name)
    finally:
        (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES) = original


def download(url, dest_dir, referer=None, fallback=None, max_bytes=None):
    original = (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES)
    _sync_file_limits()
    if max_bytes is None:
        max_bytes = MAX_TOTAL_BYTES
    try:
        return _files.download(url, dest_dir, referer, fallback, max_bytes)
    finally:
        (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES) = original


def fetch_bytes(url, timeout=30, max_bytes=None):
    original = (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES)
    _sync_file_limits()
    if max_bytes is None:
        max_bytes = MAX_TOTAL_BYTES
    try:
        return _files.fetch_bytes(url, timeout, max_bytes)
    finally:
        (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES) = original


def http_get(url, timeout=40):
    original = (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES)
    _sync_file_limits()
    from .vault import http_get as _http_get
    try:
        return _http_get(url, timeout)
    finally:
        (_files.MAX_ENTRIES, _files.MAX_FILE_BYTES, _files.MAX_NAME_LEN, _files.MAX_TOTAL_BYTES) = original


def vault_catalog(game, force=False):
    original = _config.CFG
    _config.CFG = Path(CFG)
    from .vault import vault_catalog as _vault_catalog
    try:
        return _vault_catalog(game, force)
    finally:
        _config.CFG = original


__all__ = [name for name in globals() if not name.startswith("_")]
__all__ += ["_inside", "_safe_filename", "_safe_member_name", "_strip_symlinks", "_check_total",
            "_Blocks", "_CatalogParser"]