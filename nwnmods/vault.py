import html as htmlmod
import hashlib
import json
import re
import threading
import time
import urllib.request
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlencode, urljoin, urlparse, urlsplit, urlunparse

from . import config
from ._common import Err, MAX_FILE_BYTES, UA


VAULT = "https://neverwintervault.org"
VAULT_GAMES = {"NWN:EE": "nwnee", "NWN 1": "nwn1", "All": "all"}
VAULT_TTL = 6 * 3600  # catalog is cached for 6h to avoid excessive requests
VAULT_CACHE_DEFAULT_MB = 200  # default disk cache limit for Vault images
MAX_CATALOG_PAGES = 2000
MAX_CATALOG_ITEMS = 20_000
MAX_CATALOG_PAGE_ITEMS = 500
MAX_CATALOG_CACHE_BYTES = 64 * 1024 * 1024
MAX_VAULT_PAGE_BYTES = 8 * 1024 * 1024
MAX_VAULT_IMAGE_BYTES = 16 * 1024 * 1024
MAX_PROJECT_CACHE_BYTES = 2 * 1024 * 1024
MAX_PROJECT_CACHE_FILES = 2000
MAX_PROJECT_FILES = 100
MAX_PROJECT_LINKS = 100
MIN_VAULT_REQUEST_INTERVAL = 0.3
_VAULT_REQUEST_LOCK = threading.Lock()
_PROJECT_CACHE_LOCK = threading.RLock()
_LAST_VAULT_REQUEST = 0.0


class CatalogResult(list):
    def __init__(self, items=(), complete=True, reason=None):
        super().__init__(items)
        self.complete = complete
        self.reason = reason


def cached_vault_catalog(game="nwnee"):
    if game not in set(VAULT_GAMES.values()):
        return None
    cache = config.CFG.parent / f"vault_{game}.json"
    try:
        if not cache.is_file() or cache.stat().st_size > MAX_CATALOG_CACHE_BYTES:
            return None
        if time.time() - cache.stat().st_mtime > VAULT_TTL:
            return None
        data = json.loads(cache.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if (not isinstance(data, dict) or data.get("complete") is not True or not isinstance(data.get("items"), list)
            or len(data["items"]) > MAX_CATALOG_ITEMS):
        return None
    items = data["items"]
    for item in items:
        if (not isinstance(item, dict) or not isinstance(item.get("title"), str) or len(item["title"]) > 512
                or not isinstance(item.get("url"), str) or len(item["url"]) > 2048
                or not _is_project_url(item["url"]) or "updated" not in item or "updated_raw" not in item):
            return None
        if any(not isinstance(item.get(field, ""), str) or len(item.get(field, "")) > limit
               for field, limit in (("author", 512), ("desc", 3000), ("cat", 512), ("posted", 64),
                                    ("updated", 64), ("updated_raw", 128))):
            return None
    return CatalogResult(items)


# --------------------------------------------------------------------------- image disk cache
def vault_cache_dir(directory=None) -> Path:
    """Cache folder for downloaded Vault images (overridable for tests)."""
    return Path(directory) if directory else config.cfg_dir() / "vault_cache"


def _vault_cache_name(url: str) -> str:
    """Stable file name for a URL: sha1 + image extension from the URL path."""
    ext = Path(urlparse(url).path).suffix.lower()
    if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"):
        ext = ".img"
    return hashlib.sha1(url.encode("utf-8")).hexdigest() + ext


def vault_cache_get(url: str, directory=None) -> bytes | None:
    p = vault_cache_dir(directory) / _vault_cache_name(url)
    try:
        if not p.is_file() or p.stat().st_size > MAX_VAULT_IMAGE_BYTES:
            return None
        data = p.read_bytes()
        return data if len(data) <= MAX_VAULT_IMAGE_BYTES else None
    except OSError:
        return None


def vault_cache_size(directory=None) -> int:
    d = vault_cache_dir(directory)
    try:
        return sum(f.stat().st_size for f in d.glob("*") if f.is_file())
    except OSError:
        return 0


def _vault_cache_enforce(d: Path, limit_bytes: int) -> None:
    """Delete oldest files (by mtime) until the cache fits under limit_bytes."""
    try:
        files = [f for f in d.glob("*") if f.is_file()]
        files.sort(key=lambda f: f.stat().st_mtime)
    except OSError:
        return
    total = sum(f.stat().st_size for f in files)
    for f in files:
        if total <= limit_bytes:
            break
        try:
            sz = f.stat().st_size
            f.unlink()
            total -= sz
        except OSError:
            pass


def vault_cache_put(url: str, data: bytes, directory=None, limit_mb=None) -> None:
    """Store an image on disk and enforce the size limit (oldest files first)."""
    if not isinstance(data, bytes) or len(data) > MAX_VAULT_IMAGE_BYTES:
        return
    d = vault_cache_dir(directory)
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / _vault_cache_name(url)).write_bytes(data)
    except OSError:
        return
    if limit_mb is None:
        limit_mb = config.load_cfg().get("vault_cache_mb", VAULT_CACHE_DEFAULT_MB)
    try:
        limit_mb = max(1, int(limit_mb))
    except (TypeError, ValueError):
        limit_mb = VAULT_CACHE_DEFAULT_MB
    _vault_cache_enforce(d, limit_mb * 1024 * 1024)


def vault_cache_clear(directory=None) -> int:
    """Remove every cached image; returns the number of files deleted."""
    d = vault_cache_dir(directory)
    n = 0
    try:
        for f in d.glob("*"):
            if f.is_file():
                f.unlink()
                n += 1
    except OSError:
        pass
    return n


def http_get(url: str, timeout=40, max_bytes=MAX_VAULT_PAGE_BYTES) -> str:
    global _LAST_VAULT_REQUEST
    try:
        url = validate_vault_url(url)
        if (not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes < 1
                or max_bytes > MAX_VAULT_PAGE_BYTES):
            raise Err("Invalid Vault response size limit.")
        with _VAULT_REQUEST_LOCK:
            delay = MIN_VAULT_REQUEST_INTERVAL - (time.monotonic() - _LAST_VAULT_REQUEST)
            if delay > 0:
                time.sleep(delay)
            _LAST_VAULT_REQUEST = time.monotonic()
            headers = {"User-Agent": UA}
            opener = urllib.request.build_opener(_VaultRedirectHandler())
            with opener.open(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
                charset = r.headers.get_content_charset() or "utf-8"
                data = r.read(max_bytes + 1)
                if len(data) > max_bytes:
                    raise Err("Response too large.")
                return data.decode(charset, "replace")
    except Err:
        raise
    except Exception as e:  # noqa: BLE001
        raise Err(f"Request failed: {e}")


def _is_vault_url(url):
    try:
        parsed = urlsplit(url)
    except (TypeError, ValueError):
        return False
    return parsed.scheme.lower() == "https" and parsed.netloc.casefold() == "neverwintervault.org"


class _VaultRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_vault_url(newurl):
            raise Err("Vault redirect was rejected because it left the HTTPS Neverwinter Vault host.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def validate_vault_url(url):
    if not isinstance(url, str) or len(url) > 2048 or not _is_vault_url(url):
        raise Err("Only HTTPS URLs from Neverwinter Vault are allowed.")
    parsed = urlsplit(url)
    if not parsed.path.startswith("/") or parsed.username or parsed.password:
        raise Err("Only HTTPS URLs from Neverwinter Vault are allowed.")
    return parsed._replace(fragment="").geturl()


def _is_project_url(url):
    return _is_vault_url(url) and urlsplit(url).path.startswith("/project/")


def _vault_http_get(url):
    url = validate_vault_url(url)
    return http_get(url)


def vault_fetch_bytes(url):
    global _LAST_VAULT_REQUEST
    url = validate_vault_url(url)
    cached = vault_cache_get(url)
    if cached is not None:
        return cached
    with _VAULT_REQUEST_LOCK:
        cached = vault_cache_get(url)
        if cached is not None:
            return cached
        delay = MIN_VAULT_REQUEST_INTERVAL - (time.monotonic() - _LAST_VAULT_REQUEST)
        if delay > 0:
            time.sleep(delay)
        _LAST_VAULT_REQUEST = time.monotonic()
        try:
            opener = urllib.request.build_opener(_VaultRedirectHandler())
            request = urllib.request.Request(url, headers={"User-Agent": UA})
            with opener.open(request, timeout=40) as response:
                data = response.read(MAX_VAULT_IMAGE_BYTES + 1)
        except Err:
            raise
        except Exception as e:  # noqa: BLE001
            raise Err(f"Vault image request failed: {e}") from e
        if len(data) > MAX_VAULT_IMAGE_BYTES:
            raise Err("Vault image exceeds the supported size limit.")
    vault_cache_put(url, data)
    return data


def vault_download(url, dest_dir, referer=None, fallback=None, max_bytes=MAX_FILE_BYTES):
    global _LAST_VAULT_REQUEST
    url = validate_vault_url(url)
    if referer:
        referer = validate_vault_url(referer)
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or not 1 <= max_bytes <= MAX_FILE_BYTES:
        raise Err("Invalid Vault download size limit.")
    from .files import _safe_filename

    headers = {"User-Agent": UA}
    if referer:
        headers["Referer"] = referer
    dest_dir = Path(dest_dir)
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise Err(f"Could not create Vault download folder: {e}") from e
    partial = None
    try:
        with _VAULT_REQUEST_LOCK:
            delay = MIN_VAULT_REQUEST_INTERVAL - (time.monotonic() - _LAST_VAULT_REQUEST)
            if delay > 0:
                time.sleep(delay)
            _LAST_VAULT_REQUEST = time.monotonic()
            opener = urllib.request.build_opener(_VaultRedirectHandler())
            request = urllib.request.Request(url, headers=headers)
            with opener.open(request, timeout=90) as response:
                if response.headers.get("Content-Type", "").lower().startswith("text/html"):
                    raise Err("Neverwinter Vault did not return a downloadable file.")
                disposition = response.headers.get("Content-Disposition", "")
                match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', disposition, re.I)
                name = unquote(match.group(1)) if match else Path(urlparse(response.geturl()).path).name
                name = _safe_filename(name, fallback or "download.zip")
                partial = dest_dir / f"{name}.part"
                suffix = 1
                while partial.exists():
                    partial = dest_dir / f"{name}.{suffix}.part"
                    suffix += 1
                    if suffix > 1000:
                        raise Err("Could not create a unique Vault download file.")
                total = 0
                with partial.open("xb") as output:
                    while True:
                        chunk = response.read(64 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > max_bytes:
                            raise Err(f"Vault download exceeds the size limit; partial data remains in '{partial}'.")
                        output.write(chunk)
        if total == 0:
            raise Err(f"Vault download is empty; empty file remains in '{partial}'.")
        target = partial.with_suffix("")
        if target.exists():
            raise Err(f"Vault download target already exists: {target}")
        partial.replace(target)
        return target
    except Err:
        raise
    except OSError as e:
        suffix = f" Partial data remains in '{partial}'." if partial else ""
        raise Err(f"Vault download failed: {e}.{suffix}") from e
    except Exception as e:  # noqa: BLE001
        suffix = f" Partial data remains in '{partial}'." if partial else ""
        raise Err(f"Vault download failed: {e}.{suffix}") from e


def _project_cache_path(url):
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return config.CFG.parent / "vault_projects" / f"{digest}.json"


def _project_info_valid(info, url):
    if not isinstance(info, dict) or info.get("url") != url:
        return False
    if not isinstance(info.get("title"), str) or len(info["title"]) > 512:
        return False
    if not isinstance(info.get("desc"), str) or len(info["desc"]) > 100_000:
        return False
    fields = info.get("fields")
    files = info.get("files")
    links = info.get("project_links")
    images = info.get("images")
    if not isinstance(fields, dict) or len(fields) > 100:
        return False
    if not all(isinstance(k, str) and len(k) <= 128 and isinstance(v, str) and len(v) <= 10_000
               for k, v in fields.items()):
        return False
    if not isinstance(files, list) or len(files) > MAX_PROJECT_FILES:
        return False
    if not isinstance(links, list) or len(links) > MAX_PROJECT_LINKS:
        return False
    if not isinstance(images, list) or len(images) > MAX_PROJECT_FILES:
        return False
    for file in files:
        if (not isinstance(file, dict) or not isinstance(file.get("name"), str) or len(file["name"]) > 512
                or not isinstance(file.get("url"), str) or not _is_vault_url(file["url"])):
            return False
    for link in links:
        if (not isinstance(link, dict) or not isinstance(link.get("title"), str) or len(link["title"]) > 512
                or not isinstance(link.get("url"), str) or not _is_project_url(link["url"])):
            return False
    if any(not isinstance(image, str) or not _is_vault_url(image) for image in images):
        return False
    image = info.get("image")
    return image is None or isinstance(image, str) and _is_vault_url(image)


def cached_project_info(url):
    url = validate_vault_url(url)
    path = _project_cache_path(url)
    try:
        if not path.is_file() or path.stat().st_size > MAX_PROJECT_CACHE_BYTES:
            return None
        if time.time() - path.stat().st_mtime > VAULT_TTL:
            return None
        raw = path.read_bytes()
        if len(raw) > MAX_PROJECT_CACHE_BYTES:
            return None
        info = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return info if _project_info_valid(info, url) else None


def _store_project_info(url, info):
    if not _project_info_valid(info, url):
        return
    try:
        raw = json.dumps(info, ensure_ascii=False).encode("utf-8")
        if len(raw) > MAX_PROJECT_CACHE_BYTES:
            return
        path = _project_cache_path(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            count = 0
            for candidate in path.parent.glob("*.json"):
                count += 1
                if count >= MAX_PROJECT_CACHE_FILES:
                    return
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(raw)
        temporary.replace(path)
    except OSError:
        pass


def vault_project_info(url, force=False):
    url = validate_vault_url(url)
    if not _is_project_url(url):
        raise Err("Expected a Neverwinter Vault project URL.")
    with _PROJECT_CACHE_LOCK:
        if not force:
            cached = cached_project_info(url)
            if cached is not None:
                return cached
        html = _vault_http_get(url)
        info = parse_project(html, url)
        if not _project_info_valid(info, url):
            raise Err("Vault project page contained invalid or unsupported data.")
        _store_project_info(url, info)
        return info


def _norm(t: str) -> str:
    return " ".join(t.split())


def parse_vault_updated(value, now=None):
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        return ""
    value = _norm(value)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo:
            parsed = parsed.astimezone().replace(tzinfo=None)
        return parsed.replace(microsecond=0).isoformat()
    except ValueError:
        pass
    if value.casefold() == "yesterday":
        now = now or datetime.now()
        return (now - timedelta(days=1)).replace(microsecond=0).isoformat()
    pattern = re.compile(r"(\d+)\s*(seconds?|secs?|sec|minutes?|mins?|min|hours?|hrs?|hr|days?|weeks?|wks?)\b", re.I)
    matches = list(pattern.finditer(value))
    remaining = pattern.sub("", value).strip(" ,")
    if not matches or remaining.casefold() not in ("", "ago"):
        return ""
    seconds = 0
    units = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600,
             "hr": 3600, "day": 86400, "week": 604800, "wk": 604800}
    for match in matches:
        unit = match.group(2).casefold().rstrip("s")
        unit = {"secs": "sec", "mins": "min", "hrs": "hr", "wks": "wk"}.get(unit, unit)
        if unit not in units:
            return ""
        seconds += int(match.group(1)) * units[unit]
        if seconds > 10 * 365 * 86400:
            return ""
    now = now or datetime.now()
    return (now - timedelta(seconds=seconds)).replace(microsecond=0).isoformat()


class _CatalogParser(HTMLParser):
    """Catalog tables: Capture | Name | Author | Description | Posted | Updated | Votes."""

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.items = base, []
        self.cat, self._h2, self._row, self._cell = "", None, None, None
        self.invalid = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "h2":
            self._h2 = []
        elif tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = {"t": [], "h": [], "class": a.get("class", "")}
        elif tag == "a" and self._cell is not None and a.get("href"):
            self._cell["h"].append(a["href"])
        elif tag == "br" and self._cell is not None:
            self._cell["t"].append(" ")

    def handle_endtag(self, tag):
        if tag == "h2" and self._h2 is not None:
            self.cat, self._h2 = _norm("".join(self._h2)), None
        elif tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self._finish(self._row)
            self._row = None

    def handle_data(self, d):
        if self._cell is not None:
            self._cell["t"].append(d)
        elif self._h2 is not None:
            self._h2.append(d)

    def _finish(self, row):
        texts = [_norm("".join(c["t"])) for c in row]
        idx = next((i for i, c in enumerate(row) if texts[i]
                    and any("/project/" in h for h in c["h"])), None)
        if idx is None:
            return
        href = next(h for h in row[idx]["h"] if "/project/" in h)
        url = urljoin(self.base, htmlmod.unescape(href)).split("#")[0]
        if not _is_project_url(url):
            return
        parts = urlparse(url).path.strip("/").split("/")
        def column_text(class_name, fallback_index=None):
            for cell, text in zip(row, texts):
                if class_name in (cell.get("class") or "").split():
                    return text
            if fallback_index is not None and fallback_index < len(texts):
                return texts[fallback_index]
            return ""

        author = column_text("views-field-name", idx + 1)
        desc = column_text("views-field-body", idx + 2)
        posted = column_text("views-field-created", idx + 3)
        updated_raw = column_text("views-field-changed", idx + 4 if len(texts) >= idx + 6 else None)
        vote_text = column_text("views-field-value")
        if not vote_text:
            vote_text = texts[-1] if texts else ""
        vote_text = vote_text if vote_text.lstrip("-").isdigit() else "0"
        if len(vote_text) > 12:
            self.invalid = True
            return
        votes = int(vote_text)
        title = texts[idx]
        updated = parse_vault_updated(updated_raw)
        if (len(self.items) >= MAX_CATALOG_PAGE_ITEMS or len(title) > 512 or len(author) > 512
                or len(desc) > 3000 or len(self.cat) > 512 or len(posted) > 64
                or len(updated_raw) > 128 or len(url) > 2048):
            self.invalid = True
            return
        self.items.append({
            "title": title, "url": url, "game": parts[1] if len(parts) > 1 else "",
            "cat": self.cat or (parts[2].replace("-", " ").title() if len(parts) > 2 else ""),
            "author": author, "desc": desc, "posted": posted, "updated": updated,
            "updated_raw": updated_raw, "votes": votes})


def parse_catalog(html: str, base: str):
    if not isinstance(html, str) or len(html) > MAX_VAULT_PAGE_BYTES:
        raise Err("Vault catalog page exceeds the supported size limit.")
    p = _CatalogParser(base)
    p.feed(html)
    p.close()
    if p.invalid:
        raise Err("Vault catalog page contains too many or oversized project rows.")
    m = re.search(r'<li[^>]*class="[^"]*pager-next[^"]*"[^>]*>\s*<a[^>]*href="([^"]+)"', html)
    return p.items, (urljoin(base, htmlmod.unescape(m.group(1))) if m else None)


def _catalog_order_url(url: str) -> str:
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    query["order"] = ["created"]
    query["sort"] = ["desc"]
    return urlunparse(parsed._replace(query=urlencode(sorted(query.items()), doseq=True)))


def vault_catalog(game: str, force=False, progress=None) -> CatalogResult:
    if game not in set(VAULT_GAMES.values()):
        raise Err("Unsupported Vault catalog.")
    cache = config.CFG.parent / f"vault_{game}.json"
    if not force:
        cached = cached_vault_catalog(game)
        if cached is not None:
            return cached
    items, url, seen = [], _catalog_order_url(f"{VAULT}/catalog/{game}"), set()
    complete, reason = True, None
    while url:
        if url in seen:
            complete, reason = False, "Pagination cycle detected."
            break
        if len(seen) >= MAX_CATALOG_PAGES:
            complete, reason = False, f"Catalog page limit reached ({MAX_CATALOG_PAGES})."
            break
        seen.add(url)
        if progress:
            try:
                progress(len(seen))
            except Exception:
                pass
        try:
            html = _vault_http_get(url)
            got, next_url = parse_catalog(html, url)
        except Exception as e:  # noqa: BLE001
            complete, reason = False, str(e)
            break
        items += got
        approx_bytes = sum(sum(len(str(value)) for value in item.values()) + 64 for item in items)
        if approx_bytes > MAX_CATALOG_CACHE_BYTES:
            complete, reason, url = False, "Catalog data size limit reached.", None
            break
        if next_url:
            try:
                url = _catalog_order_url(validate_vault_url(next_url))
            except Err as e:
                complete, reason, url = False, str(e), None
        else:
            url = None
    items = list({i["url"]: i for i in items}.values())
    if len(items) > MAX_CATALOG_ITEMS:
        items = items[:MAX_CATALOG_ITEMS]
        complete, reason = False, f"Catalog item limit reached ({MAX_CATALOG_ITEMS})."
    if not items and complete:
        raise Err("Could not read Vault catalog (offline or site changed?).")
    if complete:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps({"complete": True, "items": items}, ensure_ascii=False)
            if len(payload.encode("utf-8")) <= MAX_CATALOG_CACHE_BYTES:
                cache.write_text(payload, encoding="utf-8")
        except OSError:
            pass
    return CatalogResult(items, complete, reason)


class _Blocks(HTMLParser):
    BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "tr", "br", "section",
             "article", "dt", "dd", "ul", "ol", "table", "header", "footer"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.buf, self.skip = [], [], 0

    def _flush(self):
        t = _norm("".join(self.buf))
        self.buf = []
        if t:
            self.out.append(t)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        elif tag in self.BLOCK:
            self._flush()

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self._flush()

    def handle_data(self, d):
        if not self.skip:
            self.buf.append(d)


class _ProjectLinksParser(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
            "param", "source", "track", "wbr"}
    BODY_CLASSES = {"field-name-body", "field--name-body"}

    def __init__(self, base):
        super().__init__(convert_charrefs=True)
        self.base, self.depth, self.body_depth = base, 0, None
        self.anchor, self.links, self.seen = None, [], set()
        self.too_many_links = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set((attrs.get("class") or "").split())
        if tag in ("div", "section", "article") and self.body_depth is None and classes & self.BODY_CLASSES:
            self.body_depth = self.depth + 1
        if tag == "a" and self.body_depth is not None and attrs.get("href"):
            url = urljoin(self.base, htmlmod.unescape(attrs["href"]))
            if _is_project_url(url) and url not in self.seen:
                if len(self.links) >= MAX_PROJECT_LINKS:
                    self.too_many_links = True
                else:
                    self.anchor = {"url": url, "text": []}
        if tag not in self.VOID:
            self.depth += 1

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            title = _norm("".join(self.anchor["text"]))
            url = self.anchor["url"]
            if url not in self.seen:
                self.seen.add(url)
                self.links.append({"url": url, "title": title[:512]})
            self.anchor = None
        if tag not in self.VOID:
            self.depth = max(0, self.depth - 1)
        if self.body_depth is not None and self.depth < self.body_depth:
            self.body_depth = None

    def handle_data(self, data):
        if self.anchor is not None:
            self.anchor["text"].append(data)


FIELD_LABELS = {"Category": "Category", "Game": "Game", "Requirements": "Requirements",
                "Language": "Language", "Tags": "Tags", "Permissions": "Permissions"}
AUTHOR_LABELS = ("Author", "Submitted by", "Created by")


def _author_is_valid(value) -> bool:
    return isinstance(value, str) and any(char.isalnum() for char in value)


def _clean_author(value: str) -> str:
    author = _norm(value)
    while author and not author[0].isalnum():
        author = author[1:].lstrip()
    match = re.match(r"(.+?)(?:,|\s+on\s|$)", author, re.I)
    author = match.group(1).strip(" \t:;,-") if match else author.strip(" \t:;,-")
    return author if _author_is_valid(author) else ""


def _is_project_field_label(block: str) -> bool:
    labels = (*FIELD_LABELS, *AUTHOR_LABELS, "Description")
    value = block.strip().rstrip(": ").lower()
    return value in {label.lower() for label in labels} or any(
        block.lower().startswith(f"{label.lower()}:") for label in labels)


def parse_project(html: str, url: str) -> dict:
    """Extracts title, description, data and download links from a project page (best effort)."""
    if not isinstance(html, str) or len(html) > MAX_VAULT_PAGE_BYTES:
        raise Err("Vault project page exceeds the supported size limit.")
    bp = _Blocks()
    bp.feed(html)
    bp.close()
    blocks = bp.out
    m = re.search(r"<title>(.*?)</title>", html, re.S | re.I)
    title = _norm(htmlmod.unescape(m.group(1))).split("|")[0].strip() if m else ""
    if not title:
        m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S | re.I)
        title = _norm(htmlmod.unescape(re.sub(r"<[^>]+>", "", m.group(1)))) if m else url.rsplit("/", 1)[-1]
    m = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']*)', html, re.I)
    desc = _norm(htmlmod.unescape(m.group(1))) if m else ""
    longest = max((b for b in blocks if 80 <= len(b) <= 3000), key=len, default="")
    if len(longest) > len(desc):
        desc = longest
    fields = {}
    for label, key in FIELD_LABELS.items():
        for i, b in enumerate(blocks):
            if b.rstrip(": ").lower() == label.lower() and i + 1 < len(blocks):
                fields[key] = blocks[i + 1]
                break
            if b.lower().startswith(label.lower() + ":") and len(b) > len(label) + 1:
                fields[key] = b[len(label) + 1:].strip()
                break
    for i, block in enumerate(blocks):
        match = re.match(r"^(?:Author|Submitted by|Created by)\s*:\s*(.*)$", block, re.I)
        if match:
            value = match.group(1)
        elif block.strip().lower() in {label.lower() for label in AUTHOR_LABELS}:
            value = ""
        else:
            continue
        author = _clean_author(value)
        if not author:
            for candidate in blocks[i + 1:]:
                if _is_project_field_label(candidate):
                    break
                author = _clean_author(candidate)
                if author:
                    break
        if author:
            fields["Author"] = author
            break
    files, seen = [], set()
    link_parser = _ProjectLinksParser(url)
    link_parser.feed(html)
    link_parser.close()
    if link_parser.too_many_links:
        raise Err("Vault project description has too many project links.")
    pats = (r'<a\b[^>]*href="([^"]*pubdlcnt\.php\?[^\"]*fid=\d+[^\"]*)"[^>]*>(.*?)</a>',
            r'<a\b[^>]*href="([^"]*/files/project/\d+/files/[^\"]+)"[^>]*>(.*?)</a>')
    for pat in pats:
        for m in re.finditer(pat, html, re.S | re.I):
            href = urljoin(url, htmlmod.unescape(m.group(1)))
            if not _is_vault_url(href):
                continue
            label = _norm(htmlmod.unescape(re.sub(r"<[^>]+>", "", m.group(2))))
            if href not in seen:
                if len(files) >= MAX_PROJECT_FILES:
                    raise Err("Vault project has too many downloadable files.")
                seen.add(href)
                files.append({"url": href, "name": label or Path(urlparse(href).path).name or "file"})
    # All project images (page order, deduped by file name: full-size wins over thumbnail);
    # "image" stays the first one (back compat).
    order, by_name = [], {}
    pat_img = r'(?:src|href)="([^"]*/files/(?:styles/[^/"]+/public/)?project/\d+/images/[^"]+)"'
    for m in re.finditer(pat_img, html, re.I):
        u = urljoin(url, htmlmod.unescape(m.group(1)))
        if not _is_vault_url(u):
            continue
        name = Path(urlparse(u).path).name.lower()
        is_thumb = "/styles/" in u
        if name not in by_name:
            if len(by_name) >= MAX_PROJECT_FILES:
                raise Err("Vault project page has too many images.")
            by_name[name] = [u, is_thumb]
            order.append(name)
        elif by_name[name][1] and not is_thumb:
            by_name[name][0] = u  # same file, full-size version replaces the thumbnail
    imgs = [by_name[n][0] for n in order]
    image = imgs[0] if imgs else None
    return {"title": title, "url": url, "desc": desc, "fields": fields, "files": files,
            "image": image, "images": imgs, "project_links": link_parser.links}