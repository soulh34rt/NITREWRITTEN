import os
import re
import tempfile
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urlparse, urlsplit

from ._common import Err
from .erf import inspect_module, module_requirements
from .files import extract
from .vault import (cached_project_info, cached_vault_catalog, validate_vault_url, vault_download,
                    vault_project_info)


MAX_DEPENDENCY_DEPTH = 5
MAX_DEPENDENCIES = 128
MAX_CATALOG_CANDIDATES = 5
MAX_CATALOG_LOOKUPS = 2000
MAX_PLAN_NODES = 512
MAX_PLAN_UNRESOLVED = 512
MAX_MODULE_FILES = 8
MAX_SEARCH_ENTRIES = 10_000


def _normalized_name(value):
    return re.sub(r"[\W_]+", "", str(value).casefold())


def _normalized_file_name(value):
    name = str(value).replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"\.(hak|tlk|zip|7z|rar|mod|erf|tar|gz)$", "", name, flags=re.I)
    return _normalized_name(name)


def _safe_mod_name(value):
    value = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "-", str(value or "")).strip(" .-")[:80]
    if not value:
        raise Err("Mod name is empty or invalid.")
    return value


def _safe_download_name(value, url):
    raw = str(value or Path(urlparse(url).path).name).replace("\\", "/").rsplit("/", 1)[-1]
    raw = re.sub(r'[<>:"|?*\x00-\x1f]', "-", raw).strip(" .")[:120]
    return raw or "download"


def _walk_module_paths(root):
    root = Path(root)
    found, stack, seen = [], [(root, 0)], 0
    while stack:
        directory, depth = stack.pop()
        if depth > 16:
            raise Err("Archive folder nesting exceeds the module search limit.")
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    seen += 1
                    if seen > MAX_SEARCH_ENTRIES:
                        raise Err("Too many extracted files to locate module data safely.")
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append((Path(entry.path), depth + 1))
                        elif entry.is_file(follow_symlinks=False) and entry.name.casefold().endswith(".mod"):
                            found.append(Path(entry.path))
                            if len(found) > MAX_MODULE_FILES:
                                raise Err("Too many module files in one package to inspect safely.")
                    except OSError as e:
                        raise Err(f"Could not inspect extracted file: {e}") from e
        except Err:
            raise
        except OSError as e:
            raise Err(f"Could not search '{directory}' for module files: {e}") from e
    return sorted(found)


def _module_infos_from_source(library, source):
    path = Path(source)
    if path.is_dir():
        paths = _walk_module_paths(path)
        return [inspect_module(module_path) for module_path in paths]
    if path.suffix.casefold() == ".mod":
        return [inspect_module(path)]
    if path.suffix.casefold() in (".hak", ".tlk"):
        return []
    if not path.is_file():
        raise Err(f"Mod archive does not exist: {path}")
    with tempfile.TemporaryDirectory(prefix="nwnmods-deps-inspect-") as temporary:
        temporary = Path(temporary)
        extract(path, temporary, library.base / "trash")
        return [inspect_module(module_path) for module_path in _walk_module_paths(temporary)]


def _installed_module_infos(library, record):
    files = record.get("files", [])
    if not isinstance(files, list) or len(files) > MAX_SEARCH_ENTRIES:
        raise Err("Installed mod manifest has an invalid or oversized file list.")
    paths = []
    for relative in files:
        if not isinstance(relative, str):
            raise Err("Installed mod manifest contains an invalid file path.")
        rel = Path(relative)
        if rel.is_absolute() or ".." in rel.parts:
            raise Err("Installed mod manifest contains an insecure file path.")
        if rel.suffix.casefold() == ".mod":
            path = library.content_path(rel)
            if path.is_file():
                paths.append(path)
                if len(paths) > MAX_MODULE_FILES:
                    raise Err("Installed mod contains too many module files to inspect safely.")
    return [inspect_module(path) for path in paths]


def _project_url(url):
    try:
        parsed = urlsplit(url)
    except (TypeError, ValueError):
        return False
    return (parsed.scheme.lower() == "https" and parsed.netloc.casefold() == "neverwintervault.org"
            and parsed.path.startswith("/project/"))


def _catalog_candidates(requirement, catalog, cached_details):
    target = _normalized_file_name(requirement)
    if not target:
        return [], "none"
    exact = {}
    for item in catalog:
        title = item.get("title", "")
        url = item.get("url", "")
        if _normalized_name(title) == target:
            exact[url] = {"url": url, "title": title, "confidence": "exact"}
        details = cached_details.get(url)
        if details:
            for file in details.get("files", []):
                names = (file.get("name", ""), urlparse(file.get("url", "")).path.rsplit("/", 1)[-1])
                if any(_normalized_file_name(name) == target for name in names):
                    exact[url] = {"url": url, "title": title, "confidence": "exact"}
                    break
    if exact:
        candidates = sorted(exact.values(), key=lambda candidate: candidate["title"].casefold())
        return candidates[:MAX_CATALOG_CANDIDATES], "exact"

    approximate = []
    for item in catalog:
        title = item.get("title", "")
        url = item.get("url", "")
        normalized_title = _normalized_name(title)
        if not normalized_title:
            continue
        similarity = SequenceMatcher(None, target, normalized_title).ratio()
        if target in normalized_title or normalized_title in target:
            similarity = max(similarity, 0.8)
        if similarity >= 0.62:
            approximate.append({"url": url, "title": title, "confidence": "approximate", "score": similarity})
    approximate.sort(key=lambda candidate: (-candidate["score"], candidate["title"].casefold()))
    return approximate[:MAX_CATALOG_CANDIDATES], "approximate" if approximate else "none"


def _select_project_file(info, expected_name=None):
    files = info.get("files", [])
    if not isinstance(files, list) or len(files) > 100:
        return None, "invalid project file list"
    for file in files:
        if not isinstance(file, dict) or not isinstance(file.get("url"), str):
            return None, "invalid project file entry"
        validate_vault_url(file["url"])
    if expected_name:
        expected = _normalized_file_name(expected_name)
        matches = [file for file in files
                   if expected in (_normalized_file_name(file.get("name", "")),
                                   _normalized_file_name(urlparse(file["url"]).path.rsplit("/", 1)[-1]))]
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, "ambiguous project files"
    if len(files) == 1:
        return files[0], None
    if not files:
        return None, "project has no direct download"
    return None, "ambiguous project files"


def plan_install(library, mod, root_name=None, root_file_url=None, root_file_name=None,
                 project_details=None, max_depth=MAX_DEPENDENCY_DEPTH, file_choices=None):
    """Build a preview-only dependency graph from local metadata and cached Vault data."""
    if not isinstance(max_depth, int) or isinstance(max_depth, bool) or not 0 <= max_depth <= MAX_DEPENDENCY_DEPTH:
        raise Err(f"Dependency depth must be between 0 and {MAX_DEPENDENCY_DEPTH}.")
    if file_choices is not None and not isinstance(file_choices, dict):
        raise Err("Invalid project file selection map.")
    file_choices = file_choices or {}
    if len(file_choices) > MAX_PLAN_NODES:
        raise Err("Too many project file selections.")
    normalized_choices = {}
    for project_url, download_url in file_choices.items():
        project_url = validate_vault_url(project_url)
        if not _project_url(project_url):
            raise Err("File selections must be keyed by Vault project URL.")
        normalized_choices[project_url] = validate_vault_url(download_url)
    file_choices = normalized_choices
    catalog_result = cached_vault_catalog()
    catalog = list(catalog_result or [])
    if len(catalog) > MAX_CATALOG_LOOKUPS:
        catalog = catalog[:MAX_CATALOG_LOOKUPS]
    cached_details = {}
    for item in catalog:
        url = item.get("url", "") if isinstance(item, dict) else ""
        if _project_url(url):
            try:
                details = cached_project_info(url)
            except Err:
                details = None
            if details is not None:
                cached_details[url] = details

    nodes, order, unresolved, active, visited = {}, [], [], [], set()
    unresolved_keys = set()
    unresolved_overflow = False

    def add_unresolved(name, reason, source, candidates=()):
        nonlocal unresolved_overflow
        key = (str(name), str(reason), str(source))
        if key in unresolved_keys:
            return
        if len(unresolved) >= MAX_PLAN_UNRESOLVED:
            if not unresolved_overflow:
                unresolved_overflow = True
                unresolved.append({"name": "dependency plan", "reason": "too many unresolved entries",
                                   "source": "dependency graph", "confidence": "none", "candidates": []})
            return
        unresolved_keys.add(key)
        candidates = list(candidates)[:MAX_CATALOG_CANDIDATES]
        confidence = candidates[0].get("confidence", "none") if len(candidates) == 1 else (
            "ambiguous" if candidates else "none")
        unresolved.append({"name": str(name), "reason": str(reason), "source": str(source),
                           "confidence": confidence, "candidates": candidates})

    def installed_by_url(url):
        for name, record in library.mods.items():
            source_url = record.get("vault_url") or record.get("source", "")
            if source_url:
                try:
                    if validate_vault_url(source_url) == url:
                        return name
                except Err:
                    continue
        return None

    def create_installed_node(name):
        key = f"mod:{name}"
        if key not in nodes:
            if len(nodes) >= MAX_PLAN_NODES:
                add_unresolved(name, "dependency plan node limit exceeded", "dependency graph")
                return None
            record = library.mods[name]
            nodes[key] = {"key": key, "name": name, "kind": "installed", "url": record.get("vault_url", ""),
                          "source": record.get("source", ""), "download_url": None, "file_name": "",
                          "confidence": "exact", "installed": True, "enabled": bool(record.get("enabled")),
                          "root": False, "dependencies": [], "requires": record.get("requires", [])}
        return key

    def create_project_node(url, title_hint, confidence, request_name, is_root=False,
                            details=None, selected_file_url=None, selected_file_name=None):
        try:
            url = validate_vault_url(url)
        except Err as e:
            add_unresolved(title_hint or request_name or url, str(e), "Vault URL")
            return None
        if not _project_url(url):
            add_unresolved(title_hint or request_name or url, "not a Vault project URL", "Vault URL")
            return None
        info = details or cached_details.get(url)
        if info is None:
            try:
                info = vault_project_info(url)
            except Err as e:
                add_unresolved(title_hint or request_name or url, f"could not read project: {e}", "Vault")
                return None
        if not isinstance(info, dict) or not isinstance(info.get("fields"), dict):
            add_unresolved(title_hint or request_name or url, "invalid Vault project data", "Vault")
            return None
        cached_details[url] = info
        title = info.get("title") or title_hint or url.rsplit("/", 1)[-1]
        installed_name = installed_by_url(url)
        if installed_name is not None:
            return create_installed_node(installed_name)

        name = _safe_mod_name(root_name if is_root and root_name else title)
        if name in library.mods:
            add_unresolved(name, "installed mod name conflicts with this Vault project", "library")
            return None
        key = url
        if key in nodes:
            return key
        if len(nodes) >= MAX_PLAN_NODES:
            add_unresolved(name, "dependency plan node limit exceeded", "dependency graph")
            return None
        selected_file = None
        file_error = None
        raw_files = info.get("files", [])
        available_files = []
        if not isinstance(raw_files, list) or len(raw_files) > 100:
            file_error = "invalid project file list"
        else:
            try:
                for file in raw_files:
                    if not isinstance(file, dict) or not isinstance(file.get("url"), str):
                        raise Err("invalid project file entry")
                    download_url = validate_vault_url(file["url"])
                    available_files.append({"url": download_url,
                                            "name": _safe_download_name(file.get("name"), download_url)})
            except Err as e:
                file_error = str(e)
                available_files = []
        selected_url = selected_file_url or file_choices.get(url)
        if selected_url:
            try:
                selected_url = validate_vault_url(selected_url)
                selected_file = next((file for file in available_files if file["url"] == selected_url), None)
                if selected_file is None:
                    raise Err("selected file is not listed by the Vault project")
                if selected_file_name:
                    selected_file["name"] = _safe_download_name(selected_file_name, selected_url)
            except Err as e:
                file_error = str(e)
        else:
            selected_file, file_error = _select_project_file({"files": available_files}, request_name)
        node = {"key": key, "name": name, "kind": "vault", "url": url, "source": "",
                "download_url": selected_file["url"] if selected_file else None,
                "file_name": selected_file["name"] if selected_file else "",
                "confidence": confidence, "installed": False, "enabled": False, "root": is_root,
                "dependencies": [], "requires": [], "author": info.get("fields", {}).get("Author", ""),
                "available_files": available_files}
        nodes[key] = node
        if file_error:
            add_unresolved(name, file_error, "Vault project")
        return key

    def create_local_node(path, name):
        path = Path(path)
        name = _safe_mod_name(name)
        if name in library.mods:
            add_unresolved(name, "a mod with this name is already installed", "library")
            return None
        key = f"local:{path.absolute()}"
        if key not in nodes:
            if len(nodes) >= MAX_PLAN_NODES:
                add_unresolved(name, "dependency plan node limit exceeded", "dependency graph")
                return None
            nodes[key] = {"key": key, "name": name, "kind": "local", "url": "",
                          "source": str(path), "download_url": None, "file_name": path.name,
                          "confidence": "exact", "installed": False, "enabled": False,
                          "root": True, "dependencies": [], "requires": []}
        return key

    def add_child(parent_key, child_key):
        if not child_key:
            return False
        dependencies = nodes[parent_key]["dependencies"]
        if child_key in dependencies:
            return True
        if len(dependencies) >= MAX_DEPENDENCIES:
            add_unresolved(nodes[parent_key]["name"], "dependency count exceeds the supported limit",
                           "dependency graph")
            return False
        dependencies.append(child_key)
        return True

    def resolve_dependency(value, source, parent_key, depth):
        if isinstance(value, str) and (value.startswith("https://") or value.startswith("http://")):
            info = None
            child_key = create_project_node(value, value.rsplit("/", 1)[-1], "exact", "", details=info)
            if child_key and add_child(parent_key, child_key):
                visit(child_key, depth)
            return
        if not isinstance(value, str) or not value.strip() or len(value) > 512:
            add_unresolved(value, "invalid dependency name", source)
            return
        requested = value.strip()
        if requested in library.mods:
            child_key = create_installed_node(requested)
            if child_key and add_child(parent_key, child_key):
                visit(child_key, depth)
            return
        candidates, confidence = _catalog_candidates(requested, catalog, cached_details)
        if not candidates:
            reason = "Vault catalog cache unavailable" if not catalog else "no Vault candidate found"
            add_unresolved(requested, reason, source)
            return
        if len(candidates) != 1:
            add_unresolved(requested, "ambiguous candidate", source, candidates)
            return
        candidate = candidates[0]
        child_key = create_project_node(candidate["url"], candidate["title"], confidence, requested)
        if child_key and add_child(parent_key, child_key):
            visit(child_key, depth)

    def requirements_from_text(info):
        fields = info.get("fields", {}) if isinstance(info, dict) else {}
        text = fields.get("Requirements", "") if isinstance(fields, dict) else ""
        if not isinstance(text, str) or len(text) > 10_000:
            return []
        values = []
        for part in re.split(r"[,;\n]+|\s+and\s+", text, flags=re.I):
            value = re.sub(r"^(?:requires?|required|needs?)\s*[:\-]?\s*", "", part, flags=re.I).strip()
            if value and value.casefold() not in {"none", "n/a", "no requirements"}:
                values.append(value)
        if len(values) > MAX_DEPENDENCIES:
            add_unresolved(info.get("title", "Vault project"), "too many declared dependencies", "Vault Requirements")
        return values[:MAX_DEPENDENCIES]

    def visit(key, depth):
        if depth > max_depth:
            add_unresolved(nodes[key]["name"], f"maximum dependency depth {max_depth} exceeded", "dependency graph")
            return
        if key in active:
            chain = " -> ".join(nodes[part]["name"] for part in active + [key])
            add_unresolved(nodes[key]["name"], f"dependency cycle: {chain}", "dependency graph")
            return
        if key in visited:
            return
        active.append(key)
        node = nodes[key]
        project_info = None
        module_infos = []
        if node["kind"] == "installed":
            record = library.mods[node["name"]]
            if not node["enabled"]:
                add_unresolved(node["name"], "installed mod is disabled; enable it manually", "library")
            declared = record.get("requires", [])
            if not isinstance(declared, list) or len(declared) > MAX_DEPENDENCIES:
                add_unresolved(node["name"], "invalid requires metadata", "manifest")
                declared = []
            for requirement in declared:
                resolve_dependency(requirement, "requires", key, depth + 1)
            module_infos = _installed_module_infos(library, record)
            vault_url = record.get("vault_url", "")
            if vault_url:
                try:
                    project_info = cached_project_info(vault_url) or vault_project_info(vault_url)
                except Err as e:
                    add_unresolved(node["name"], f"could not read Vault metadata: {e}", "Vault")
        elif node["kind"] == "local":
            module_infos = _module_infos_from_source(library, node["source"])
        elif node["kind"] == "vault":
            project_info = cached_details.get(node["url"]) or cached_project_info(node["url"]) \
                or vault_project_info(node["url"])

        for module_info in module_infos:
            try:
                statuses = module_requirements(module_info, library.user, library._aliases())
            except Err as e:
                add_unresolved(node["name"], f"could not inspect module requirements: {e}", "module.ifo")
                continue
            for status in statuses:
                if not status["installed"]:
                    resolve_dependency(status["name"], "module requirements", key, depth + 1)

        if project_info:
            for requirement in requirements_from_text(project_info):
                resolve_dependency(requirement, "Vault Requirements", key, depth + 1)
            links = project_info.get("project_links", [])
            if not isinstance(links, list) or len(links) > 100:
                add_unresolved(node["name"], "invalid project link list", "Vault description")
            else:
                for link in links:
                    if not isinstance(link, dict) or not isinstance(link.get("url"), str):
                        add_unresolved(node["name"], "invalid project link", "Vault description")
                        continue
                    url = link["url"]
                    if not _project_url(url):
                        add_unresolved(link.get("title", url), "link is not an HTTPS Vault project",
                                       "Vault description")
                        continue
                    child_key = create_project_node(url, link.get("title", ""), "exact", link.get("title", ""))
                    if child_key and add_child(key, child_key):
                        visit(child_key, depth + 1)
        active.pop()
        visited.add(key)
        if (not node["installed"] and (node["kind"] == "local" or node.get("download_url"))
                and key not in order):
            order.append(key)

    if isinstance(mod, str) and mod in library.mods:
        root_key = create_installed_node(mod)
    elif isinstance(mod, str) and (mod.startswith("https://") or mod.startswith("http://")):
        url = validate_vault_url(mod)
        details = project_details or cached_project_info(url) or vault_project_info(url)
        root_key = create_project_node(url, root_name or details.get("title", ""), "exact", "",
                                       is_root=True, details=details, selected_file_url=root_file_url,
                                       selected_file_name=root_file_name)
    else:
        path = Path(mod)
        if not path.exists():
            raise Err(f"Mod or project not found: {path}")
        root_key = create_local_node(path, root_name or path.stem)
    if root_key is None:
        root_key = "unresolved:root"
    else:
        visit(root_key, 0)
    items = list(nodes.values())
    items_by_key = {item["key"]: item for item in items}
    ready = not unresolved and all(items_by_key[key]["kind"] == "local" or items_by_key[key].get("download_url")
                                   for key in order)
    return {"root": root_key, "items": items, "items_by_key": items_by_key, "order": order,
            "unresolved": unresolved, "ready": ready, "max_depth": max_depth}


def execute_plan(library, plan, selected=None, lowercase=True, on_conflict=None):
    """Execute a confirmed plan; rollback prior installs to trash if any step fails."""
    if not isinstance(plan, dict) or not isinstance(plan.get("items_by_key"), dict):
        raise Err("Invalid dependency plan.")
    if not plan.get("ready"):
        raise Err("Dependency plan has unresolved items; resolve them before installing.")
    order = plan.get("order", [])
    selected_keys = set(order if selected is None else selected)
    if not selected_keys <= set(order):
        raise Err("The selected dependencies do not belong to this plan.")
    root = plan.get("root")
    if root in order and root not in selected_keys:
        raise Err("The root mod must remain selected.")
    items = plan["items_by_key"]
    installed = []
    download_root = None
    try:
        for index, key in enumerate(order):
            if key not in selected_keys:
                continue
            node = items[key]
            if node.get("installed"):
                continue
            if node["kind"] == "local":
                archive = Path(node["source"])
            else:
                url = validate_vault_url(node["download_url"])
                if download_root is None:
                    download_root = library._new_trash_root("dependency-downloads")
                download_dir = download_root / str(index)
                download_dir.mkdir(parents=True, exist_ok=True)
                archive = vault_download(url, download_dir, node.get("url"), node.get("file_name"))
            requires = [items[dep]["name"] for dep in node.get("dependencies", []) if dep in items]
            installed_name = library.install(archive, node["name"], lowercase, on_conflict,
                                             source=node.get("url") or node.get("source"),
                                             vault_url=node.get("url") or "", requires=requires,
                                             author=node.get("author", ""))
            installed.append(installed_name)
    except Exception as e:  # noqa: BLE001
        rollback_errors = []
        for name in reversed(installed):
            try:
                library.remove(name)
            except Exception as rollback_error:  # noqa: BLE001
                rollback_errors.append(f"{name}: {rollback_error}")
        if rollback_errors:
            message = "; ".join(rollback_errors)
            raise Err(f"Dependency installation failed: {e}; rollback incomplete: {message}") from e
        raise Err(f"Dependency installation failed; prior installs were moved to trash: {e}") from e
    return installed