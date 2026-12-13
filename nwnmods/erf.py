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
                raw_name, resource_id, restype, _ = struct.unpack_from("<16sIHH", key_data, index * ERF_KEY_SIZE)
            except struct.error as e:
                raise Err("Truncated ERF key table.") from e
            if resource_id != index:
                raise Err("ERF key resource ID does not match its table index.")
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


GFF_HEADER_SIZE = 56
GFF_RECORD_SIZE = 12
GFF_LABEL_SIZE = 16
MAX_MODULE_IFO_BYTES = 16 * 1024 * 1024
MAX_GFF_STRUCTS = 20_000
MAX_GFF_FIELDS = 100_000
MAX_GFF_LABELS = 100_000
MAX_GFF_STRINGS = 4096
MAX_GFF_STRING_BYTES = 1024 * 1024
MAX_GFF_DEPTH = 64
MAX_GFF_NODES = 100_000
IFO_RESOURCE_TYPE = 2014
MAX_REQUIREMENT_DIR_ENTRIES = 100_000
MAX_HAK_FILES = 128
MAX_HAK_INDEX_RESOURCES = 200_000


@dataclass(frozen=True)
class _GffField:
    index: int
    label: str
    field_type: int
    value: int


def _gff_range(offset, length, file_size, label):
    if offset < GFF_HEADER_SIZE or length < 0 or offset > file_size or length > file_size - offset:
        raise Err(f"Invalid GFF {label} range.")
    return offset, offset + length


def _check_gff_sections(sections):
    used = sorted((start, end, name) for name, (start, end) in sections.items() if end > start)
    for previous, current in zip(used, used[1:]):
        if current[0] < previous[1]:
            raise Err(f"GFF {current[2]} overlaps {previous[2]}.")


class _GffReader:
    """Bounded reader for the BioWare Aurora GFF V3.2 tables used by module.ifo."""

    def __init__(self, data):
        if len(data) < GFF_HEADER_SIZE:
            raise Err("GFF data has a truncated header.")
        if len(data) > MAX_MODULE_IFO_BYTES:
            raise Err("module.ifo exceeds the supported GFF size limit.")
        self.data = data
        try:
            self.file_type, self.version = struct.unpack_from("<4s4s", data)
            self.file_type = self.file_type.decode("ascii")
            self.version = self.version.decode("ascii")
            values = struct.unpack_from("<12I", data, 8)
        except (UnicodeDecodeError, struct.error) as e:
            raise Err("GFF data has an invalid header.") from e
        if self.version != "V3.2":
            raise Err(f"Unsupported GFF version: {self.version!r}; expected 'V3.2'.")

        (struct_offset, struct_count, field_offset, field_count, label_offset, label_count,
         data_offset, data_size, field_indices_offset, field_indices_size,
         list_indices_offset, list_indices_size) = values
        if not 1 <= struct_count <= MAX_GFF_STRUCTS:
            raise Err(f"GFF structure count is outside the supported limit ({MAX_GFF_STRUCTS}).")
        if field_count > MAX_GFF_FIELDS or label_count > MAX_GFF_LABELS:
            raise Err("GFF field or label count exceeds the supported limit.")
        if data_size > MAX_MODULE_IFO_BYTES or field_indices_size > MAX_MODULE_IFO_BYTES:
            raise Err("GFF data tables exceed the supported size limit.")
        if list_indices_size > MAX_MODULE_IFO_BYTES:
            raise Err("GFF list table exceeds the supported size limit.")
        if field_indices_size % 4 or list_indices_size % 4:
            raise Err("GFF index table size is not DWORD-aligned.")

        sizes = {
            "struct table": (struct_offset, struct_count * GFF_RECORD_SIZE),
            "field table": (field_offset, field_count * GFF_RECORD_SIZE),
            "label table": (label_offset, label_count * GFF_LABEL_SIZE),
            "field data": (data_offset, data_size),
            "field indices": (field_indices_offset, field_indices_size),
            "list indices": (list_indices_offset, list_indices_size),
        }
        sections = {"header": (0, GFF_HEADER_SIZE)}
        for label, (offset, size) in sizes.items():
            if size:
                sections[label] = _gff_range(offset, size, len(data), label)
        _check_gff_sections(sections)

        struct_data = self._slice(struct_offset, struct_count * GFF_RECORD_SIZE, len(data), "struct table")
        field_data = self._slice(field_offset, field_count * GFF_RECORD_SIZE, len(data), "field table")
        label_data = self._slice(label_offset, label_count * GFF_LABEL_SIZE, len(data), "label table")
        self.field_data = self._slice(data_offset, data_size, len(data), "field data") if data_size else b""
        field_indices = self._slice(field_indices_offset, field_indices_size, len(data), "field indices") \
            if field_indices_size else b""
        self.list_indices = self._slice(list_indices_offset, list_indices_size, len(data), "list indices") \
            if list_indices_size else b""

        self.structs = [struct.unpack_from("<III", struct_data, i * GFF_RECORD_SIZE)
                        for i in range(struct_count)]
        if self.structs[0][0] != 0xFFFFFFFF:
            raise Err("GFF root structure has an invalid type marker.")
        raw_fields = [struct.unpack_from("<III", field_data, i * GFF_RECORD_SIZE)
                      for i in range(field_count)]
        labels = []
        for i in range(label_count):
            raw = label_data[i * GFF_LABEL_SIZE:(i + 1) * GFF_LABEL_SIZE]
            nul = raw.find(b"\x00")
            if nul >= 0:
                if any(raw[nul:]):
                    raise Err("Invalid padding in GFF label table.")
                raw = raw[:nul]
            try:
                label = raw.decode("ascii")
            except UnicodeDecodeError as e:
                raise Err("GFF label is not ASCII.") from e
            if not label:
                raise Err("GFF contains an empty field label.")
            labels.append(label)

        self.fields = []
        for index, (field_type, label_index, value) in enumerate(raw_fields):
            if field_type > 15:
                raise Err(f"Unsupported GFF field type {field_type}.")
            if label_index >= len(labels):
                raise Err("GFF field references a label outside the label table.")
            self.fields.append(_GffField(index, labels[label_index], field_type, value))

        self.struct_fields = []
        field_indices_count = field_indices_size // 4
        for _, first, count in self.structs:
            if count > field_count:
                raise Err("GFF structure field count exceeds the field table.")
            if count == 0:
                indexes = ()
            elif count == 1:
                indexes = (first,)
            else:
                if first % 4:
                    raise Err("GFF structure field index offset is not aligned.")
                start = first // 4
                if start > field_indices_count or count > field_indices_count - start:
                    raise Err("GFF structure field indices are outside the index table.")
                indexes = struct.unpack_from(f"<{count}I", field_indices, first)
            if any(index >= field_count for index in indexes):
                raise Err("GFF structure references a field outside the field table.")
            self.struct_fields.append(tuple(self.fields[index] for index in indexes))

        self.string_values = {}
        self.locstring_values = {}
        self.list_values = {}
        for field in self.fields:
            self._validate_field(field)
        self._validate_depth()

    def _slice(self, offset, size, file_size, label):
        if size == 0:
            return b""
        if offset < GFF_HEADER_SIZE or offset > file_size or size > file_size - offset:
            raise Err(f"Invalid GFF {label} offset or size.")
        return self.data[offset:offset + size]

    def _data_slice(self, offset, size, label):
        if offset > len(self.field_data) or size > len(self.field_data) - offset:
            raise Err(f"Invalid GFF {label} offset or size.")
        return self.field_data[offset:offset + size]

    def _prefixed_string(self, offset, label, max_size=MAX_GFF_STRING_BYTES):
        size_header = self._data_slice(offset, 4, label)
        length = struct.unpack("<I", size_header)[0]
        if length > max_size:
            raise Err(f"GFF {label} exceeds the string size limit.")
        raw = self._data_slice(offset + 4, length, label)
        return raw.decode("cp1252", errors="replace").rstrip("\x00")

    def _resref(self, offset):
        length = self._data_slice(offset, 1, "ResRef")[0]
        if length > 16:
            raise Err("GFF ResRef exceeds the 16-character limit.")
        raw = self._data_slice(offset + 1, length, "ResRef")
        return raw.decode("cp1252", errors="replace")

    def _decode_locstring(self, offset):
        total_size = struct.unpack("<I", self._data_slice(offset, 4, "localized string"))[0]
        if total_size < 8 or total_size > MAX_GFF_STRING_BYTES:
            raise Err("Invalid GFF localized string size.")
        body = self._data_slice(offset + 4, total_size, "localized string")
        _, count = struct.unpack_from("<II", body)
        if count > MAX_GFF_STRINGS:
            raise Err("GFF localized string count exceeds the supported limit.")
        cursor = 8
        strings = []
        for _ in range(count):
            if len(body) - cursor < 8:
                raise Err("Truncated GFF localized string entry.")
            _, length = struct.unpack_from("<II", body, cursor)
            cursor += 8
            if length > MAX_GFF_STRING_BYTES or length > len(body) - cursor:
                raise Err("Invalid GFF localized string length.")
            strings.append(body[cursor:cursor + length].decode("cp1252", errors="replace").rstrip("\x00"))
            cursor += length
        if cursor != len(body):
            raise Err("GFF localized string size does not match its entries.")
        return strings

    def _read_list(self, offset):
        if offset % 4:
            raise Err("GFF list offset is not DWORD-aligned.")
        if offset > len(self.list_indices) or len(self.list_indices) - offset < 4:
            raise Err("Invalid GFF list count offset or size.")
        count = struct.unpack_from("<I", self.list_indices, offset)[0]
        if count > MAX_GFF_STRUCTS:
            raise Err("GFF list count exceeds the supported limit.")
        byte_count = count * 4
        if byte_count > len(self.list_indices) - offset - 4:
            raise Err("Invalid GFF list indices offset or size.")
        indexes = self.list_indices[offset + 4:offset + 4 + byte_count]
        values = struct.unpack(f"<{count}I", indexes) if count else ()
        if any(index >= len(self.structs) for index in values):
            raise Err("GFF list references a structure outside the struct table.")
        return tuple(values)

    def _validate_field(self, field):
        kind, value = field.field_type, field.value
        if kind in (6, 7, 9):
            self._data_slice(value, 8, "64-bit field")
        elif kind == 10:
            self.string_values[field.index] = self._prefixed_string(value, "CExoString")
        elif kind == 11:
            self.string_values[field.index] = self._resref(value)
        elif kind == 12:
            self.locstring_values[field.index] = self._decode_locstring(value)
        elif kind == 13:
            size = struct.unpack("<I", self._data_slice(value, 4, "void field"))[0]
            if size > MAX_GFF_STRING_BYTES:
                raise Err("GFF void field exceeds the supported size limit.")
            self._data_slice(value + 4, size, "void field")
        elif kind == 14 and value >= len(self.structs):
            raise Err("GFF field references a structure outside the struct table.")
        elif kind == 15:
            self.list_values[field.index] = self._read_list(value)

    def _validate_depth(self):
        stack = [(0, 0, frozenset())]
        visits = 0
        while stack:
            struct_index, depth, ancestors = stack.pop()
            if depth > MAX_GFF_DEPTH:
                raise Err(f"GFF structure nesting exceeds the limit ({MAX_GFF_DEPTH}).")
            if struct_index in ancestors:
                raise Err("GFF contains a cyclic structure/list reference.")
            ancestors = ancestors | {struct_index}
            for field in self.struct_fields[struct_index]:
                if field.field_type == 14:
                    children = (field.value,)
                elif field.field_type == 15:
                    children = self.list_values[field.index]
                else:
                    continue
                for child in children:
                    visits += 1
                    if visits > MAX_GFF_NODES:
                        raise Err("GFF structure graph exceeds the supported node limit.")
                    stack.append((child, depth + 1, ancestors))

    def field(self, struct_index, label):
        for field in self.struct_fields[struct_index]:
            if field.label == label:
                return field
        return None

    def string_field(self, struct_index, label):
        field = self.field(struct_index, label)
        if field is None:
            return None
        if field.field_type != 10:
            raise Err(f"GFF field '{label}' is not a CExoString.")
        return self.string_values[field.index]

    def locstring_field(self, struct_index, label):
        field = self.field(struct_index, label)
        if field is None:
            return None
        if field.field_type != 12:
            raise Err(f"GFF field '{label}' is not a CExoLocString.")
        return self.locstring_values[field.index]

    def list_field(self, struct_index, label):
        field = self.field(struct_index, label)
        if field is None:
            return None
        if field.field_type != 15:
            raise Err(f"GFF field '{label}' is not a list.")
        return self.list_values[field.index]


def _module_resref(value, label):
    value = value.strip()
    if (not value or len(value) > 16 or any(ord(char) < 32 or char in "/\\:\x00" for char in value)
            or value in (".", "..")):
        raise Err(f"Invalid {label} resource reference in module.ifo.")
    return value


def inspect_module(path):
    """Read the display name and hak/TLK requirements from a MOD ERF container."""
    archive = ErfArchive(path)
    if archive.file_type != "MOD ":
        raise Err("Module inspection requires a MOD container.")
    matches = [resource for resource in archive.resources
               if resource.resref == "module" and resource.restype == IFO_RESOURCE_TYPE]
    if not matches:
        raise Err("Module container does not contain module.ifo.")
    if len(matches) != 1:
        raise Err("Module container contains ambiguous module.ifo resources.")
    if matches[0].size > MAX_MODULE_IFO_BYTES:
        raise Err("module.ifo exceeds the supported GFF size limit.")
    gff = _GffReader(archive.extract_resource("module", IFO_RESOURCE_TYPE))
    if gff.file_type != "IFO ":
        raise Err(f"module.ifo has an unexpected GFF type: {gff.file_type!r}.")

    name = ""
    name_field = gff.field(0, "Mod_Name")
    if name_field is not None:
        if name_field.field_type == 12:
            name = next((text for text in gff.locstring_field(0, "Mod_Name") if text.strip()), "")
        elif name_field.field_type == 10:
            name = gff.string_field(0, "Mod_Name") or ""
        else:
            raise Err("module.ifo field 'Mod_Name' has an unsupported GFF type.")
    if not name.strip():
        name = Path(path).stem

    haks = []
    hak_structs = gff.list_field(0, "Mod_HakList")
    if hak_structs is not None:
        for struct_index in hak_structs:
            hak = gff.string_field(struct_index, "Mod_Hak")
            if hak is None:
                raise Err("A Mod_HakList entry has no Mod_Hak CExoString.")
            if hak.strip():
                haks.append(_module_resref(hak, "hak"))
    if not haks:
        legacy_hak = gff.string_field(0, "Mod_Hak")
        if legacy_hak and legacy_hak.strip():
            haks.append(_module_resref(legacy_hak, "hak"))

    custom_tlk = gff.string_field(0, "Mod_CustomTlk")
    if custom_tlk and custom_tlk.strip():
        custom_tlk = _module_resref(custom_tlk, "custom TLK")
    else:
        custom_tlk = None
    return {"name": name.strip(), "haks": haks, "custom_tlk": custom_tlk}


def _directory_match_paths(directory, wanted):
    found = {}
    try:
        with os.scandir(directory) as entries:
            for index, entry in enumerate(entries):
                if index >= MAX_REQUIREMENT_DIR_ENTRIES:
                    raise Err(f"Too many entries to search in '{directory}'.")
                name = entry.name.casefold()
                if name in wanted and entry.is_file():
                    found[name] = Path(entry.path)
                    if found.keys() >= wanted:
                        break
    except FileNotFoundError:
        return found
    except OSError as e:
        raise Err(f"Could not search '{directory}' for installed content: {e}") from e
    return found


def _directory_matches(directory, wanted):
    return set(_directory_match_paths(directory, wanted))


def module_requirements(info, user_dir, aliases=None):
    """Return installed status for module hak/TLK requirements in the selected install."""
    if not isinstance(info, dict):
        raise Err("Invalid module inspection data.")
    if aliases is not None and not isinstance(aliases, dict):
        raise Err("Invalid folder alias configuration.")
    aliases = aliases or {}
    try:
        user_dir = Path(user_dir)
    except (TypeError, ValueError) as e:
        raise Err("Invalid installation data folder.") from e

    requested = []
    folders = {}
    haks = info.get("haks", [])
    if not isinstance(haks, (list, tuple)):
        raise Err("Invalid hak list in module inspection data.")
    for hak in haks:
        name = _module_resref(hak, "hak")
        filename = f"{name}.hak"
        requested.append(("HAK", name, "hak", filename))
        folders.setdefault("hak", []).append(filename.casefold())
    custom_tlk = info.get("custom_tlk")
    if custom_tlk:
        name = _module_resref(custom_tlk, "custom TLK")
        filename = f"{name}.tlk"
        requested.append(("TLK", name, "tlk", filename))
        folders.setdefault("tlk", []).append(filename.casefold())

    found_by_folder = {}
    for folder, filenames in folders.items():
        directories = [user_dir / folder]
        alias = aliases.get(folder)
        if alias:
            try:
                alias_dir = Path(alias)
            except (TypeError, ValueError) as e:
                raise Err(f"Invalid {folder} folder alias.") from e
            if str(alias_dir).casefold() not in {str(path).casefold() for path in directories}:
                directories.append(alias_dir)
        wanted = set(filenames)
        found = set()
        for directory in directories:
            remaining = wanted - found
            if not remaining:
                break
            found.update(_directory_matches(directory, remaining))
        found_by_folder[folder] = found

    return [{"kind": kind, "name": name, "installed": filename.casefold() in found_by_folder[folder]}
            for kind, name, folder, filename in requested]


def _hak_search_dirs(user_dir, aliases):
    if user_dir is None:
        raise Err("A selected installation is required to resolve HAK names.")
    try:
        user_dir = Path(user_dir)
    except (TypeError, ValueError) as e:
        raise Err("Invalid installation data folder.") from e
    directories = []
    alias = aliases.get("hak")
    if alias:
        try:
            directories.append(Path(alias))
        except (TypeError, ValueError) as e:
            raise Err("Invalid hak folder alias.") from e
    default_dir = user_dir / "hak"
    if str(default_dir).casefold() not in {str(path).casefold() for path in directories}:
        directories.append(default_dir)
    return directories


def _resolve_hak_path(name, user_dir, aliases):
    filename = f"{name}.hak".casefold()
    for directory in _hak_search_dirs(user_dir, aliases):
        matches = _directory_match_paths(directory, {filename})
        if filename in matches:
            return matches[filename]
    raise Err(f"HAK '{name}' is not installed in the selected installation or its aliases.")


def _hak_inputs(module_or_hak_list):
    if isinstance(module_or_hak_list, dict):
        haks = module_or_hak_list.get("haks")
        if not isinstance(haks, (list, tuple)):
            raise Err("Module inspection data has no valid hak list.")
        return [(hak, None) for hak in haks]
    if isinstance(module_or_hak_list, (str, os.PathLike)):
        items = [module_or_hak_list]
    elif isinstance(module_or_hak_list, (list, tuple)):
        items = list(module_or_hak_list)
    else:
        raise Err("Expected a module path or a list of hak files/names.")
    if not items:
        raise Err("Provide a module or at least one hak.")
    try:
        module_paths = [Path(item) for item in items if Path(item).suffix.casefold() == ".mod"]
    except (TypeError, ValueError) as e:
        raise Err("Invalid module or hak path.") from e
    if module_paths:
        if len(items) != 1 or len(module_paths) != 1 or not module_paths[0].is_file():
            raise Err("A module path must be provided alone and must exist.")
        return [(hak, None) for hak in inspect_module(module_paths[0])["haks"]]
    return [(item, None) for item in items]


def hak_conflicts(module_or_hak_list, user_dir=None, aliases=None):
    """Index HAK resource keys in load order; report duplicates without reading payloads."""
    if aliases is not None and not isinstance(aliases, dict):
        raise Err("Invalid folder alias configuration.")
    aliases = aliases or {}
    inputs = _hak_inputs(module_or_hak_list)
    if len(inputs) > MAX_HAK_FILES:
        raise Err(f"Too many HAK files to compare (limit {MAX_HAK_FILES}).")

    resolved = []
    names = set()
    for item, _ in inputs:
        try:
            candidate = Path(item)
            is_file = candidate.is_file()
        except (TypeError, ValueError, OSError) as e:
            raise Err("Invalid hak file or resource reference.") from e
        if is_file:
            if candidate.suffix.casefold() != ".hak":
                raise Err(f"Expected a .hak file, got '{candidate.name}'.")
            path = candidate
            name = candidate.stem
        else:
            raw_name = str(item).strip()
            if raw_name.casefold().endswith(".hak"):
                raw_name = raw_name[:-4]
            name = _module_resref(raw_name, "hak")
            path = _resolve_hak_path(name, user_dir, aliases)
        name_key = name.casefold()
        if name_key in names:
            raise Err(f"HAK '{name}' is listed more than once.")
        names.add(name_key)
        resolved.append((name, path))

    resource_owners = {}
    summaries = []
    resource_count = 0
    for name, path in resolved:
        archive = ErfArchive(path)
        if archive.file_type != "HAK ":
            raise Err(f"'{path}' is not an NWN HAK container.")
        resource_count += len(archive.resources)
        if resource_count > MAX_HAK_INDEX_RESOURCES:
            raise Err(f"HAK resource index exceeds the limit ({MAX_HAK_INDEX_RESOURCES}).")
        seen_in_hak = set()
        for resource in archive.resources:
            key = (resource.resref.casefold(), resource.restype)
            if key in seen_in_hak:
                raise Err(f"HAK '{name}' contains duplicate resource '{resource.resref}' type {resource.restype}.")
            seen_in_hak.add(key)
            resource_owners.setdefault(key, []).append(name)
        summaries.append({"name": name, "resources": len(archive.resources),
                          "conflicts_won": 0, "conflicts_lost": 0})

    # NWNWiki's Content Load Order says the highest (first loaded) hakpack wins;
    # Mod_HakList order is its load order: https://nwn.wiki/display/NWN1/Content+Load+Order
    summary_by_name = {summary["name"]: summary for summary in summaries}
    conflicts = []
    for (resref, restype), owners in sorted(resource_owners.items()):
        if len(owners) < 2:
            continue
        summary_by_name[owners[0]]["conflicts_won"] += 1
        for loser in owners[1:]:
            summary_by_name[loser]["conflicts_lost"] += 1
        conflicts.append({"resref": resref, "restype": restype, "winner": owners[0],
                          "owners": owners, "shadowed": owners[1:]})
    return {"haks": summaries, "conflicts": conflicts}