import os
import struct
from dataclasses import dataclass
from pathlib import Path

from ._common import Err, MAX_FILE_BYTES, MAX_TOTAL_BYTES


ERF_HEADER_SIZE = 160
ERF_KEY_SIZE = 24
ERF_RESOURCE_SIZE = 8
MAX_ERF_ENTRIES = 20_000
MAX_ERF_LANGUAGES = 128
MAX_ERF_LOCALIZED_BYTES = 1024 * 1024
ERF_TYPES = {"MOD ", "HAK ", "ERF "}


@dataclass(frozen=True)
class ErfResource:
    resref: str
    restype: int
    offset: int
    size: int


def _checked_range(offset, length, file_size, label, min_offset=0):
    if offset < min_offset or length < 0 or offset > file_size or length > file_size - offset:
        raise Err(f"Invalid {label} range in ERF archive.")
    return offset, offset + length


def _read_at(stream, offset, length, file_size, label, min_offset=0):
    _checked_range(offset, length, file_size, label, min_offset)
    try:
        stream.seek(offset)
        data = stream.read(length)
    except OSError as e:
        raise Err(f"Could not read {label} from ERF archive: {e}") from e
    if len(data) != length:
        raise Err(f"Truncated {label} in ERF archive.")
    return data


def _check_sections(sections):
    used = sorted((start, end, name) for name, (start, end) in sections.items() if end > start)
    for previous, current in zip(used, used[1:]):
        if current[0] < previous[1]:
            raise Err(f"ERF {current[2]} overlaps {previous[2]}.")


def _validate_localized_strings(data, count):
    cursor = 0
    for _ in range(count):
        if len(data) - cursor < 8:
            raise Err("Truncated localized string table in ERF archive.")
        _, length = struct.unpack_from("<II", data, cursor)
        cursor += 8
        if length > len(data) - cursor:
            raise Err("Invalid localized string length in ERF archive.")
        cursor += length
    if cursor != len(data):
        raise Err("Localized string count does not match its ERF table size.")


class ErfArchive:
    """Read an ERF V1.0 container without loading its resource payloads."""

    def __init__(self, path):
        self.path = Path(path)
        try:
            with self.path.open("rb") as stream:
                self.file_size = os.fstat(stream.fileno()).st_size
                header = stream.read(ERF_HEADER_SIZE)
                if len(header) < ERF_HEADER_SIZE:
                    raise Err("ERF archive has a truncated header.")
                self._read_header(header)
                self.resources = self._read_resources(stream)
        except Err:
            raise
        except OSError as e:
            raise Err(f"Could not read ERF archive '{self.path}': {e}") from e

    def _read_header(self, header):
        try:
            self.file_type, version = struct.unpack_from("<4s4s", header)
            values = struct.unpack_from("<9I", header, 8)
            self.file_type = self.file_type.decode("ascii")
            version = version.decode("ascii")
        except (UnicodeDecodeError, struct.error) as e:
            raise Err("ERF archive has an invalid header.") from e
        if self.file_type not in ERF_TYPES:
            raise Err(f"Unsupported ERF container type: {self.file_type!r}.")
        if version != "V1.0":
            raise Err(f"Unsupported ERF version: {version!r}; expected 'V1.0'.")

        (self.language_count, localized_size, self.entry_count, localized_offset,
         keys_offset, resources_offset, _, _, _) = values
        if self.entry_count > MAX_ERF_ENTRIES:
            raise Err(f"ERF contains too many resources (limit {MAX_ERF_ENTRIES}).")
        if self.language_count > MAX_ERF_LANGUAGES or localized_size > MAX_ERF_LOCALIZED_BYTES:
            raise Err("ERF localized string table exceeds the supported limits.")
        if bool(self.language_count) != bool(localized_size):
            raise Err("ERF localized string count and size are inconsistent.")

        self._localized_offset = localized_offset
        self._localized_size = localized_size
        self._keys_offset = keys_offset
        self._resources_offset = resources_offset
        self._keys_size = self.entry_count * ERF_KEY_SIZE
        self._resources_size = self.entry_count * ERF_RESOURCE_SIZE
        sections = {"header": (0, ERF_HEADER_SIZE)}
        if localized_size:
            sections["localized string table"] = _checked_range(
                localized_offset, localized_size, self.file_size, "localized string table", ERF_HEADER_SIZE)
        if self._keys_size:
            sections["key table"] = _checked_range(
                keys_offset, self._keys_size, self.file_size, "key table", ERF_HEADER_SIZE)
        if self._resources_size:
            sections["resource table"] = _checked_range(
                resources_offset, self._resources_size, self.file_size, "resource table", ERF_HEADER_SIZE)
        _check_sections(sections)
        self._data_start = max(end for _, end in sections.values())

    def _read_resources(self, stream):
        if self._localized_size:
            localized = _read_at(stream, self._localized_offset, self._localized_size, self.file_size,
                                 "localized string table", ERF_HEADER_SIZE)
            _validate_localized_strings(localized, self.language_count)

        key_data = _read_at(stream, self._keys_offset, self._keys_size, self.file_size,
                            "key table", ERF_HEADER_SIZE) if self._keys_size else b""
        resource_data = _read_at(stream, self._resources_offset, self._resources_size, self.file_size,
                                 "resource table", ERF_HEADER_SIZE) if self._resources_size else b""
        resources = []
        ranges = []
        total_size = 0
        for index in range(self.entry_count):
            try:
                raw_name, _, restype, _ = struct.unpack_from("<16sIHH", key_data, index * ERF_KEY_SIZE)
            except struct.error as e:
                raise Err("Truncated ERF key table.") from e
            nul = raw_name.find(b"\x00")
            if nul >= 0:
                if any(raw_name[nul:]):
                    raise Err("Invalid resource name padding in ERF key table.")
                raw_name = raw_name[:nul]
            try:
                resref = raw_name.decode("ascii").lower()
            except UnicodeDecodeError as e:
                raise Err("ERF resource name is not ASCII.") from e
            if not resref or any(ord(char) < 32 or char in "/\\" for char in resref):
                raise Err("ERF contains an invalid resource name.")

            offset, size = struct.unpack_from("<II", resource_data, index * ERF_RESOURCE_SIZE)
            if size > MAX_FILE_BYTES:
                raise Err(f"ERF resource '{resref}' exceeds the per-file size limit.")
            total_size += size
            if total_size > MAX_TOTAL_BYTES:
                raise Err("ERF resources exceed the total size limit.")
            start, end = _checked_range(offset, size, self.file_size, f"resource '{resref}'", self._data_start)
            if end > start:
                ranges.append((start, end, resref))
            resources.append(ErfResource(resref, restype, offset, size))

        ranges.sort()
        for previous, current in zip(ranges, ranges[1:]):
            if current[0] < previous[1]:
                raise Err(f"ERF resource '{current[2]}' overlaps resource '{previous[2]}'.")
        return resources

    def list_resources(self):
        return [(resource.resref, resource.restype) for resource in self.resources]

    def extract_resource(self, resref, restype):
        name = str(resref).casefold()
        matches = [r for r in self.resources if r.resref.casefold() == name and r.restype == restype]
        if not matches:
            raise Err(f"ERF resource '{resref}' (type {restype}) not found.")
        if len(matches) != 1:
            raise Err(f"ERF resource '{resref}' (type {restype}) is ambiguous.")
        resource = matches[0]
        try:
            with self.path.open("rb") as stream:
                if os.fstat(stream.fileno()).st_size != self.file_size:
                    raise Err("ERF archive changed after it was opened.")
                return _read_at(stream, resource.offset, resource.size, self.file_size,
                                f"resource '{resource.resref}'", self._data_start)
        except Err:
            raise
        except OSError as e:
            raise Err(f"Could not extract ERF resource '{resource.resref}': {e}") from e