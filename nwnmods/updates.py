from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from ._common import Err
from .files import _safe_filename
from .vault import (cached_project_info, cached_vault_catalog, parse_vault_updated, validate_vault_url,
                    vault_catalog, vault_download, vault_project_info)


MAX_UPDATE_RECORDS = 10_000


class UpdateList(list):
    def __init__(self, items=(), complete=True, reason=None):
        super().__init__(items)
        self.complete = complete
        self.reason = reason


def _record_vault_url(record):
    value = record.get("vault_url") or record.get("source", "")
    if not value:
        return ""
    try:
        url = validate_vault_url(value)
    except Err:
        return ""
    return url if urlparse(url).path.startswith("/project/") else ""


def _catalog_game(url):
    parts = urlparse(url).path.strip("/").split("/")
    if len(parts) > 1 and parts[0] == "project" and parts[1] in {"nwnee", "nwn1"}:
        return parts[1]
    return "nwnee"


def parse_update_date(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        normalized = parse_vault_updated(value)
        if not normalized:
            return None
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None
    if parsed.tzinfo:
        try:
            parsed = parsed.astimezone().replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            return None
    return parsed


def check_updates(library, catalog=None):
    if catalog is None:
        if not isinstance(library.mods, dict) or len(library.mods) > MAX_UPDATE_RECORDS:
            raise Err("Installed mod manifest is invalid or too large to check for updates.")
        games = {_catalog_game(url) for record in library.mods.values()
                 if isinstance(record, dict) and (url := _record_vault_url(record))}
        if not games:
            return UpdateList()
        catalog_items = []
        complete, reasons = True, []
        for game in sorted(games):
            part = cached_vault_catalog(game) or vault_catalog(game)
            catalog_items.extend(part)
            if not getattr(part, "complete", True):
                complete = False
                if getattr(part, "reason", None):
                    reasons.append(part.reason)
            if len(catalog_items) > MAX_UPDATE_RECORDS:
                raise Err("Vault catalogs are too large to check for updates safely.")
        catalog = UpdateList(catalog_items, complete, "; ".join(reasons) or None)
    complete = getattr(catalog, "complete", True)
    reason = getattr(catalog, "reason", None)
    if not isinstance(catalog, (list, tuple)) or len(catalog) > MAX_UPDATE_RECORDS:
        raise Err("Vault catalog is invalid or too large to check for updates.")
    catalog_by_url = {}
    for item in catalog:
        if not isinstance(item, dict) or not isinstance(item.get("url"), str):
            continue
        try:
            url = validate_vault_url(item["url"])
        except Err:
            continue
        if not urlparse(url).path.startswith("/project/"):
            continue
        catalog_by_url[url] = item

    updates = []
    if not isinstance(library.mods, dict) or len(library.mods) > MAX_UPDATE_RECORDS:
        raise Err("Installed mod manifest is invalid or too large to check for updates.")
    for name, record in library.mods.items():
        if not isinstance(name, str) or not isinstance(record, dict):
            raise Err("Installed mod manifest contains an invalid update record.")
        source_url = _record_vault_url(record)
        if not source_url:
            continue
        try:
            url = validate_vault_url(source_url)
        except Err:
            continue
        if not urlparse(url).path.startswith("/project/"):
            continue
        item = catalog_by_url.get(url)
        if item is None:
            continue
        installed_at = parse_update_date(record.get("date", ""))
        updated_at = parse_update_date(item.get("updated", ""))
        if updated_at is None and item.get("updated_raw"):
            updated_at = parse_update_date(parse_vault_updated(item["updated_raw"]))
        if installed_at is None or updated_at is None:
            continue
        if updated_at > installed_at:
            updates.append({"name": name, "url": url, "title": item.get("title", name),
                            "installed_at": installed_at.isoformat(timespec="seconds"),
                            "updated": updated_at.isoformat(timespec="seconds")})
    return UpdateList(updates, complete, reason)


def update_plan(library, name, update=None, file_url=None):
    if name not in library.mods:
        raise Err(f"Mod '{name}' is not installed.")
    if not isinstance(library.mods[name], dict):
        raise Err(f"Installed mod '{name}' has invalid metadata.")
    if update is None:
        update = next((item for item in check_updates(library) if item["name"] == name), None)
        if update is None:
            raise Err(f"No Vault update is available for '{name}'.")
    if not isinstance(update, dict):
        raise Err("Invalid Vault update record.")
    record = library.mods[name]
    try:
        url = validate_vault_url(update.get("url") or _record_vault_url(record))
    except Err as e:
        raise Err(f"Mod '{name}' has no valid Neverwinter Vault project URL.") from e
    if not urlparse(url).path.startswith("/project/") or _record_vault_url(record) != url:
        raise Err("Update project does not match the installed mod provenance.")
    installed_at = parse_update_date(record.get("date", ""))
    updated_at = parse_update_date(update.get("updated", ""))
    if installed_at is None or updated_at is None or updated_at <= installed_at:
        raise Err("Vault update date is missing, ambiguous, or not newer than the installed version.")
    details = cached_project_info(url) or vault_project_info(url)
    files = details.get("files", [])
    if not isinstance(files, list) or len(files) > 100:
        raise Err("Vault project has an invalid or oversized download list.")
    safe_files = []
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            raise Err("Vault project contains an invalid download entry.")
        download_url = validate_vault_url(entry["url"])
        safe_files.append({"url": download_url,
                           "name": _safe_filename(entry.get("name", ""), Path(urlparse(download_url).path).name)})
    selected_file = None
    if file_url:
        file_url = validate_vault_url(file_url)
        selected_file = next((item for item in safe_files if item["url"] == file_url), None)
        if selected_file is None:
            raise Err("Selected update file is not listed by the Vault project.")
    elif len(safe_files) == 1:
        selected_file = safe_files[0]
    reason = None
    if selected_file is None:
        reason = ("Select a direct Vault file before updating." if safe_files
                  else "Vault project has no direct download.")
    fields = details.get("fields", {})
    if not isinstance(fields, dict):
        fields = {}
    author = fields.get("Author", "")
    version = fields.get("Version", "")
    if not isinstance(author, str) or len(author) > 512:
        author = ""
    if not isinstance(version, str) or len(version) > 128:
        version = ""
    return {"name": name, "url": url, "updated": update.get("updated", ""),
            "files": safe_files, "file": selected_file, "ready": selected_file is not None,
            "reason": reason, "author": author, "version": version}


def execute_update(library, name, plan, lowercase=True, on_conflict=None):
    if not isinstance(plan, dict) or not plan.get("ready") or plan.get("name") != name:
        raise Err("Update plan is incomplete or does not match the installed mod.")
    if name not in library.mods:
        raise Err(f"Mod '{name}' is no longer installed.")
    if not isinstance(library.mods[name], dict):
        raise Err(f"Installed mod '{name}' has invalid metadata.")
    url = validate_vault_url(plan.get("url", ""))
    file = plan.get("file")
    if not isinstance(file, dict) or not isinstance(file.get("url"), str):
        raise Err("Update plan has no selected Vault file.")
    file_url = validate_vault_url(file["url"])
    files = plan.get("files")
    if not isinstance(files, list) or len(files) > 100:
        raise Err("Update plan has an invalid or oversized file list.")
    planned_urls = set()
    for entry in files:
        if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
            raise Err("Update plan contains an invalid file entry.")
        planned_urls.add(validate_vault_url(entry["url"]))
    if file_url not in planned_urls:
        raise Err("Selected update file is not part of this plan.")
    original = library.mods[name]
    if _record_vault_url(original) != url:
        raise Err("Update plan provenance no longer matches the installed mod.")
    installed_at = parse_update_date(original.get("date", ""))
    updated_at = parse_update_date(plan.get("updated", ""))
    if installed_at is None or updated_at is None or updated_at <= installed_at:
        raise Err("Update plan is stale or no longer newer than the installed version.")
    requires = original.get("requires", [])
    if (not isinstance(requires, list) or len(requires) > 128
            or any(not isinstance(item, str) or not item or len(item) > 80 for item in requires)):
        raise Err("Installed mod has invalid dependency metadata.")
    download_root = library._new_trash_root("update-downloads")
    download_dir = download_root / "download"
    download_dir.mkdir(parents=True, exist_ok=True)
    archive = vault_download(file_url, download_dir, url, file.get("name", "download.zip"))
    was_enabled = bool(original.get("enabled", True))
    preserved = {key: original[key] for key in ("notes", "rating", "group", "dependents") if key in original}
    library.remove(name, force_deps=True)
    try:
        library.install(archive, name, lowercase, on_conflict, source=url, vault_url=url,
                        requires=requires, author=plan.get("author", ""), version=plan.get("version", ""))
        library.mods[name].update(preserved)
        library.save()
        if not was_enabled:
            library.disable(name, force_deps=True)
    except Exception as e:  # noqa: BLE001
        raise Err(f"Update failed; the previous version and downloaded file remain in .nwnmods/trash/: {e}") from e
    return {"name": name, "url": url, "updated": plan.get("updated", ""),
            "backup_dir": str(library.base / "trash"), "download": str(archive)}