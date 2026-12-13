import json
from pathlib import Path
from urllib.parse import urlparse

from ._common import Err
from .dependencies import plan_install
from .vault import validate_vault_url


PACK_SCHEMA_VERSION = 1
MAX_PACK_BYTES = 2 * 1024 * 1024
MAX_PACK_MODS = 1000
MAX_PACK_SETS = 100
MAX_PACK_MEMBERS = 1000


def _pack_label(value, field):
    if (not isinstance(value, str) or not value.strip() or len(value) > 80
            or value.strip() in {".", ".."}
            or any(ord(char) < 32 or char in "/\\:" for char in value)):
        raise Err(f"Invalid {field} in mod pack.")
    return value.strip()


def _pack_project_url(value):
    try:
        url = validate_vault_url(value)
    except Err as e:
        raise Err("Mod pack URLs must use HTTPS on neverwintervault.org.") from e
    if not urlparse(url).path.startswith("/project/"):
        raise Err("Mod pack URLs must point to a Neverwinter Vault project.")
    return url


def _record_url(record):
    value = record.get("vault_url") or record.get("source", "")
    if not value:
        return ""
    try:
        return _pack_project_url(value)
    except Err:
        return ""


def _validated_local_layout(library):
    groups = library.d.get("groups", {})
    profiles = library.d.get("profiles", {})
    if not isinstance(groups, dict) or not isinstance(profiles, dict):
        raise Err("Installed group/profile metadata is invalid.")
    for collection, entries, limit in (("group", groups, MAX_PACK_SETS),
                                       ("profile", profiles, MAX_PACK_SETS)):
        if len(entries) > limit:
            raise Err(f"Installed {collection} metadata exceeds the pack limit.")
        for name, members in entries.items():
            _pack_label(name, f"installed {collection} name")
            if not isinstance(members, list) or len(members) > MAX_PACK_MEMBERS:
                raise Err(f"Installed {collection} '{name}' has an invalid mod list.")
            if any(not isinstance(member, str) or len(member) > 80 for member in members):
                raise Err(f"Installed {collection} '{name}' contains an invalid mod name.")
    return groups, profiles


def validate_pack(data):
    required_keys = {"schema_version", "name", "mods", "group_order", "groups", "profiles"}
    if not isinstance(data, dict) or set(data) != required_keys:
        raise Err("Mod pack schema is invalid or contains unsupported fields.")
    if type(data["schema_version"]) is not int or data["schema_version"] != PACK_SCHEMA_VERSION:
        raise Err("Unsupported mod pack schema version.")
    pack_name = _pack_label(data["name"], "pack name")
    mods = data["mods"]
    if not isinstance(mods, list) or not 1 <= len(mods) <= MAX_PACK_MODS:
        raise Err("Mod pack must contain a supported number of mods.")
    urls, names = set(), set()
    normalized_mods = []
    for item in mods:
        if not isinstance(item, dict) or set(item) != {"url", "name", "version"}:
            raise Err("Mod pack contains an invalid mod record.")
        url = _pack_project_url(item["url"])
        name = _pack_label(item["name"], "mod name")
        version = item["version"]
        if not isinstance(version, str) or len(version) > 128:
            raise Err("Mod pack contains an invalid version string.")
        if url in urls or name.casefold() in names:
            raise Err("Mod pack contains duplicate mod URLs or names.")
        urls.add(url)
        names.add(name.casefold())
        normalized_mods.append({"url": url, "name": name, "version": version})

    group_order = data["group_order"]
    groups = data["groups"]
    profiles = data["profiles"]
    if (not isinstance(group_order, list) or len(group_order) > MAX_PACK_SETS
            or not isinstance(groups, list) or len(groups) != len(group_order)
            or not isinstance(profiles, list) or len(profiles) > MAX_PACK_SETS):
        raise Err("Mod pack group/profile layout is invalid or too large.")
    seen_groups, grouped_urls = set(), set()
    normalized_group_order, normalized_groups = [], []
    for order, group in zip(group_order, groups):
        name = _pack_label(order, "group order name")
        if not isinstance(group, dict) or set(group) != {"name", "mods"} or group["name"] != name:
            raise Err("Mod pack group order does not match its group entries.")
        if name.casefold() in seen_groups:
            raise Err("Mod pack contains duplicate group names.")
        seen_groups.add(name.casefold())
        members = group["mods"]
        if not isinstance(members, list) or len(members) > MAX_PACK_MEMBERS:
            raise Err("Mod pack group has an invalid or oversized mod list.")
        local_seen, group_urls = set(), []
        for value in members:
            url = _pack_project_url(value)
            if url not in urls or url in local_seen or url in grouped_urls:
                raise Err("Mod pack group references an unknown or duplicate mod.")
            local_seen.add(url)
            grouped_urls.add(url)
            group_urls.append(url)
        normalized_group_order.append(name)
        normalized_groups.append({"name": name, "mods": group_urls})

    seen_profiles = set()
    normalized_profiles = []
    for profile in profiles:
        if not isinstance(profile, dict) or set(profile) != {"name", "mods"}:
            raise Err("Mod pack contains an invalid profile entry.")
        name = _pack_label(profile["name"], "profile name")
        if name.casefold() in seen_profiles:
            raise Err("Mod pack contains duplicate profile names.")
        seen_profiles.add(name.casefold())
        members = profile["mods"]
        if not isinstance(members, list) or len(members) > MAX_PACK_MEMBERS:
            raise Err("Mod pack profile has an invalid or oversized mod list.")
        local_seen = set()
        for value in members:
            url = _pack_project_url(value)
            if url not in urls or url in local_seen:
                raise Err("Mod pack profile references an unknown or duplicate mod.")
            local_seen.add(url)
        normalized_profiles.append({"name": name, "mods": [_pack_project_url(value) for value in members]})
    return {"schema_version": PACK_SCHEMA_VERSION, "name": pack_name, "mods": normalized_mods,
            "group_order": normalized_group_order, "groups": normalized_groups,
            "profiles": normalized_profiles}


def export_pack(library, name):
    name = _pack_label(name, "pack name")
    if not isinstance(library.mods, dict) or len(library.mods) > MAX_PACK_MODS * 10:
        raise Err("Installed mod manifest is invalid or too large to export.")
    active = []
    names_to_urls = {}
    urls = set()
    for mod_name, record in library.mods.items():
        if not isinstance(mod_name, str) or not isinstance(record, dict):
            raise Err("Installed mod manifest contains an invalid record.")
        if not isinstance(record.get("enabled"), bool):
            raise Err("Installed mod manifest contains an invalid enabled state.")
        if not record["enabled"]:
            continue
        url = _record_url(record)
        if not url:
            continue
        if url in urls:
            raise Err("Two active mods refer to the same Vault project; cannot export an unambiguous pack.")
        mod_name = _pack_label(mod_name, "mod name")
        version = record.get("version", "")
        if not isinstance(version, str) or len(version) > 128:
            raise Err(f"Mod '{mod_name}' has invalid version metadata.")
        urls.add(url)
        names_to_urls[mod_name] = url
        active.append({"url": url, "name": mod_name, "version": version})
        if len(active) > MAX_PACK_MODS:
            raise Err(f"Mod pack exceeds the {MAX_PACK_MODS}-mod limit.")
    if not active:
        raise Err("No active Vault-linked mods are available to export.")

    groups_data, profiles_data = _validated_local_layout(library)
    group_order, groups = [], []
    memberships = set()
    if len(groups_data) > MAX_PACK_SETS or len(profiles_data) > MAX_PACK_SETS:
        raise Err("Installed group/profile metadata exceeds the pack limits.")
    for group_name, member_names in groups_data.items():
        group_name = _pack_label(group_name, "group name")
        if not isinstance(member_names, list) or len(member_names) > MAX_PACK_MEMBERS:
            raise Err(f"Group '{group_name}' has invalid membership metadata.")
        member_urls = []
        for mod_name in member_names:
            if not isinstance(mod_name, str):
                raise Err(f"Group '{group_name}' contains an invalid mod name.")
            url = names_to_urls.get(mod_name)
            if url:
                if url in memberships:
                    raise Err("An active mod belongs to more than one group; cannot export its layout.")
                memberships.add(url)
                member_urls.append(url)
        group_order.append(group_name)
        groups.append({"name": group_name, "mods": member_urls})
    profiles = []
    for profile_name, member_names in profiles_data.items():
        profile_name = _pack_label(profile_name, "profile name")
        if not isinstance(member_names, list) or len(member_names) > MAX_PACK_MEMBERS:
            raise Err(f"Profile '{profile_name}' has invalid membership metadata.")
        profile_urls = []
        for mod in member_names:
            if not isinstance(mod, str):
                raise Err(f"Profile '{profile_name}' contains an invalid mod name.")
            url = names_to_urls.get(mod)
            if url and url not in profile_urls:
                profile_urls.append(url)
        profiles.append({"name": profile_name, "mods": profile_urls})
    return validate_pack({"schema_version": PACK_SCHEMA_VERSION, "name": name, "mods": active,
                          "group_order": group_order, "groups": groups, "profiles": profiles})


def serialize_pack(data):
    data = validate_pack(data)
    content = json.dumps(data, ensure_ascii=False, indent=2)
    if len(content.encode("utf-8")) > MAX_PACK_BYTES:
        raise Err("Serialized mod pack exceeds the size limit.")
    return content


def write_pack(data, dest):
    content = serialize_pack(data)
    path = Path(dest)
    try:
        with path.open("x", encoding="utf-8") as stream:
            stream.write(content)
            stream.write("\n")
    except FileExistsError as e:
        raise Err(f"Refusing to overwrite existing pack file: {path}") from e
    except OSError as e:
        raise Err(f"Could not write mod pack '{path}': {e}") from e
    return path


def load_pack(src):
    path = Path(src)
    try:
        if not path.is_file() or path.stat().st_size > MAX_PACK_BYTES:
            raise Err("Mod pack file is missing or exceeds the size limit.")
        with path.open("rb") as stream:
            raw = stream.read(MAX_PACK_BYTES + 1)
        if len(raw) > MAX_PACK_BYTES:
            raise Err("Mod pack file exceeds the size limit.")
        data = json.loads(raw.decode("utf-8"))
    except Err:
        raise
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as e:
        raise Err(f"Could not read mod pack: {e}") from e
    return validate_pack(data)


def plan_import_pack(library, pack, file_choices=None):
    pack = validate_pack(pack)
    if file_choices is not None and not isinstance(file_choices, dict):
        raise Err("Invalid pack download file selection.")
    file_choices = file_choices or {}
    if len(file_choices) > MAX_PACK_MODS * 5:
        raise Err("Too many selected download files.")
    normalized_choices = {}
    for project_url, file_url in file_choices.items():
        project_url = _pack_project_url(project_url)
        normalized_choices[project_url] = validate_vault_url(file_url)
    file_choices = normalized_choices

    groups, profiles = _validated_local_layout(library)
    if not isinstance(library.mods, dict) or len(library.mods) > MAX_PACK_MODS * 10:
        raise Err("Installed mod manifest is invalid or too large to import a pack.")
    unresolved = []
    local_group_names = {name.casefold() for name in groups}
    local_profile_names = {name.casefold() for name in profiles}
    for group in pack["groups"]:
        if group["name"].casefold() in local_group_names:
            unresolved.append({"name": group["name"], "reason": "group name already exists locally",
                               "source": "local layout", "candidates": []})
    for profile in pack["profiles"]:
        if profile["name"].casefold() in local_profile_names:
            unresolved.append({"name": profile["name"], "reason": "profile name already exists locally",
                               "source": "local layout", "candidates": []})

    installed_by_url = {}
    for local_name, record in library.mods.items():
        if not isinstance(local_name, str) or not isinstance(record, dict):
            raise Err("Installed mod manifest contains an invalid record.")
        url = _record_url(record)
        if url:
            if url in installed_by_url:
                raise Err("Multiple installed mods share a Vault URL; pack import is ambiguous.")
            installed_by_url[url] = local_name

    for group in pack["groups"]:
        for url in group["mods"]:
            local_name = installed_by_url.get(url)
            if local_name:
                current_group = library.mods[local_name].get("group", "")
                if current_group and current_group != group["name"]:
                    unresolved.append({"name": local_name,
                                       "reason": f"already belongs to local group '{current_group}'",
                                       "source": "local layout", "candidates": []})

    all_items, items_by_key, order, already_installed = [], {}, [], []
    used_file_choices = set()
    ready = True
    for mod in pack["mods"]:
        url = mod["url"]
        if url in installed_by_url:
            already_installed.append({**mod, "installed_name": installed_by_url[url]})
        try:
            subplan = plan_install(library, url, root_name=mod["name"], file_choices=file_choices)
        except Err as e:
            unresolved.append({"name": mod["name"], "reason": str(e), "source": "dependency plan", "candidates": []})
            ready = False
            continue
        if not subplan.get("ready"):
            ready = False
        for item in subplan.get("items", []):
            if item.get("url") in file_choices and item.get("download_url") == file_choices[item["url"]]:
                used_file_choices.add(item["url"])
        for item in subplan.get("items", []):
            key = item["key"]
            if key not in items_by_key:
                copied = dict(item)
                copied["dependencies"] = list(item.get("dependencies", []))
                items_by_key[key] = copied
                all_items.append(copied)
            else:
                for dependency in item.get("dependencies", []):
                    if dependency not in items_by_key[key]["dependencies"]:
                        items_by_key[key]["dependencies"].append(dependency)
        for key in subplan.get("order", []):
            if key not in order:
                order.append(key)
        unresolved.extend(subplan.get("unresolved", []))

    for project_url in file_choices.keys() - used_file_choices:
        unresolved.append({"name": project_url, "reason": "selected file was not used by the plan",
                           "source": "file selection", "candidates": []})

    unresolved = unresolved[:MAX_PACK_MODS * 5]
    ready = ready and not unresolved and all(
        items_by_key[key].get("kind") == "local" or items_by_key[key].get("download_url") for key in order)
    return {"pack": pack, "items": all_items, "items_by_key": items_by_key, "order": order,
            "root": None, "unresolved": unresolved, "ready": ready,
            "already_installed": already_installed,
            "to_install": [mod for mod in pack["mods"] if mod["url"] not in installed_by_url],
            "group_order": list(pack["group_order"]), "groups": pack["groups"], "profiles": pack["profiles"]}


def execute_pack_import(library, plan):
    if (not isinstance(plan, dict) or not plan.get("ready") or not isinstance(plan.get("items_by_key"), dict)
            or not isinstance(plan.get("order"), list)):
        raise Err("Mod pack plan is incomplete; resolve its items before importing.")
    pack = validate_pack(plan.get("pack"))
    local_groups, local_profiles = _validated_local_layout(library)
    group_names = {name.casefold() for name in local_groups}
    profile_names = {name.casefold() for name in local_profiles}
    for group in pack["groups"]:
        if group["name"].casefold() in group_names:
            raise Err(f"Group '{group['name']}' was created after the preview; refusing to overwrite it.")
    for profile in pack["profiles"]:
        if profile["name"].casefold() in profile_names:
            raise Err(f"Profile '{profile['name']}' was created after the preview; refusing to overwrite it.")

    old_groups = {name: list(members) for name, members in library.d.get("groups", {}).items()}
    old_profiles = {name: list(members) for name, members in library.d.get("profiles", {}).items()}
    old_mod_groups = {}
    for name, record in library.mods.items():
        if not isinstance(record, dict):
            raise Err("Installed mod manifest contains an invalid record.")
        old_mod_groups[name] = record.get("group", "")
    dependency_plan = {key: plan[key] for key in ("root", "items", "items_by_key", "order", "unresolved", "ready")}
    installed = library.execute_install_plan(dependency_plan)
    try:
        url_to_name = {}
        for local_name, record in library.mods.items():
            url = _record_url(record)
            if url:
                if url in url_to_name and url_to_name[url] != local_name:
                    raise Err("Multiple installed mods share a Vault URL; refusing to map pack layout.")
                url_to_name[url] = local_name
        for mod in pack["mods"]:
            if mod["url"] not in url_to_name:
                raise Err(f"Imported mod '{mod['name']}' is missing after installation.")
        groups = library.d.setdefault("groups", {})
        for group in pack["groups"]:
            names = [url_to_name[url] for url in group["mods"]]
            groups[group["name"]] = names
            for name in names:
                previous = library.mods[name].get("group", "")
                if previous and previous in groups and name in groups[previous]:
                    groups[previous].remove(name)
                library.mods[name]["group"] = group["name"]
        profiles = library.d.setdefault("profiles", {})
        for profile in pack["profiles"]:
            profiles[profile["name"]] = [url_to_name[url] for url in profile["mods"]]
        library.save()
    except Exception as e:  # noqa: BLE001
        library.d["groups"] = old_groups
        library.d["profiles"] = old_profiles
        for name, group in old_mod_groups.items():
            if name in library.mods:
                library.mods[name]["group"] = group
        try:
            library.save()
        except Exception:
            pass
        rollback_errors = []
        for name in reversed(installed):
            try:
                library.remove(name, force_deps=True)
            except Exception as rollback_error:  # noqa: BLE001
                rollback_errors.append(f"{name}: {rollback_error}")
        if rollback_errors:
            raise Err(f"Pack import failed: {e}; rollback incomplete: {'; '.join(rollback_errors)}") from e
        raise Err(f"Pack import failed; installed files were moved to trash: {e}") from e
    return {"installed": installed, "already_installed": [item["installed_name"] for item in plan["already_installed"]],
            "pack": pack["name"]}