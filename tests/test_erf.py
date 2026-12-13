import struct
from pathlib import Path

import pytest

import nwnmods
from nwnmods import Err, config as config_module
from nwnmods.erf import ErfArchive, hak_conflicts, inspect_module, module_requirements
from nwnmods.gui import _sort_treeview


def build_erf(entries=(), file_type=b"MOD ", version=b"V1.0"):
    keys_offset = 160
    resources_offset = keys_offset + len(entries) * 24
    data_offset = resources_offset + len(entries) * 8
    key_table = bytearray()
    resource_table = bytearray()
    resource_data = bytearray()
    for index, (resref, restype, content) in enumerate(entries):
        key_table.extend(struct.pack("<16sIHH", resref.encode("ascii"), index, restype, 0))
        resource_table.extend(struct.pack("<II", data_offset + len(resource_data), len(content)))
        resource_data.extend(content)
    header = struct.pack("<4s4s9I116s", file_type, version, 0, 0, len(entries), 160,
                         keys_offset, resources_offset, 0, 0, 0, b"\x00" * 116)
    return header + key_table + resource_table + resource_data


def write_erf(tmp_path, data):
    path = tmp_path / "sample.mod"
    path.write_bytes(data)
    return path


def build_module_gff(name="Test Module", haks=(), tlk=None, legacy_hak=None, version=b"V3.2", resref=None):
    field_data = bytearray()
    list_indices = bytearray()
    root_fields = []
    child_fields = []
    structs = [(0, 0, 0)]

    def add_string(label, value, field_type=10):
        encoded = value.encode("cp1252")
        offset = len(field_data)
        if field_type == 11:
            field_data.extend(bytes((len(encoded),)))
        else:
            field_data.extend(struct.pack("<I", len(encoded)))
        field_data.extend(encoded)
        return label, field_type, offset

    if name is not None:
        encoded = name.encode("cp1252")
        payload = struct.pack("<II", 0xFFFFFFFF, 1) + struct.pack("<II", 0, len(encoded)) + encoded
        offset = len(field_data)
        field_data.extend(struct.pack("<I", len(payload)))
        field_data.extend(payload)
        root_fields.append(("Mod_Name", 12, offset))
    if haks is not None:
        list_offset = len(list_indices)
        list_indices.extend(struct.pack("<I", len(haks)))
        list_indices.extend(struct.pack(f"<{len(haks)}I", *range(1, len(haks) + 1)) if haks else b"")
        root_fields.append(("Mod_HakList", 15, list_offset))
        for hak in haks:
            child_fields.append(add_string("Mod_Hak", hak))
            structs.append((0, 0, 1))
    if tlk:
        root_fields.append(add_string("Mod_CustomTlk", tlk))
    if legacy_hak:
        root_fields.append(add_string("Mod_Hak", legacy_hak))
    if resref is not None:
        root_fields.append(add_string("Test_ResRef", resref, 11))

    fields = root_fields + child_fields
    for index in range(len(child_fields)):
        structs[index + 1] = (0, len(root_fields) + index, 1)
    labels = list(dict.fromkeys(field[0] for field in fields))
    label_indexes = {label: index for index, label in enumerate(labels)}
    field_records = b"".join(struct.pack("<III", field_type, label_indexes[label], value)
                             for label, field_type, value in fields)
    field_indices = bytearray()
    if len(root_fields) == 1:
        structs[0] = (0xFFFFFFFF, 0, 1)
    elif root_fields:
        structs[0] = (0xFFFFFFFF, 0, len(root_fields))
        field_indices.extend(struct.pack(f"<{len(root_fields)}I", *range(len(root_fields))))
    else:
        structs[0] = (0xFFFFFFFF, 0, 0)
    struct_records = b"".join(struct.pack("<III", *item) for item in structs)
    label_records = b"".join(label.encode("ascii").ljust(16, b"\x00") for label in labels)

    structs_offset = 56
    fields_offset = structs_offset + len(struct_records)
    labels_offset = fields_offset + len(field_records)
    data_offset = labels_offset + len(label_records)
    indices_offset = data_offset + len(field_data)
    lists_offset = indices_offset + len(field_indices)
    header = struct.pack("<4s4s12I", b"IFO ", version,
                         structs_offset, len(structs), fields_offset, len(fields),
                         labels_offset, len(labels), data_offset, len(field_data),
                         indices_offset, len(field_indices), lists_offset, len(list_indices))
    return (header + struct_records + field_records + label_records + field_data
            + field_indices + list_indices)


def build_module_erf(tmp_path, gff=None):
    gff = build_module_gff() if gff is None else gff
    return write_erf(tmp_path, build_erf([("module", 2014, gff)]))


def build_nested_gff(depth):
    structs = struct.pack("<III", 0xFFFFFFFF, 0, 1)
    structs += b"".join(struct.pack("<III", 0, index, 1) for index in range(1, depth))
    structs += struct.pack("<III", 0, 0, 0)
    fields = b"".join(struct.pack("<III", 15, 0, index * 8) for index in range(depth))
    labels = b"Next".ljust(16, b"\x00")
    lists = b"".join(struct.pack("<II", 1, index + 1) for index in range(depth))
    structs_offset = 56
    fields_offset = structs_offset + len(structs)
    labels_offset = fields_offset + len(fields)
    lists_offset = labels_offset + len(labels)
    header = struct.pack("<4s4s12I", b"IFO ", b"V3.2",
                         structs_offset, depth + 1, fields_offset, depth,
                         labels_offset, 1, lists_offset, 0,
                         lists_offset, 0, lists_offset, len(lists))
    return header + structs + fields + labels + lists


def test_erf_lists_resources_and_extracts_only_the_requested_resource(tmp_path):
    path = write_erf(tmp_path, build_erf([
        ("module", 2014, b"module-info"),
        ("tiles", 2012, b"area-data"),
    ]))

    archive = ErfArchive(path)

    assert [(resource.resref, resource.restype) for resource in archive.resources] == [
        ("module", 2014), ("tiles", 2012),
    ]
    assert archive.extract_resource("MODULE", 2014) == b"module-info"


@pytest.mark.parametrize("file_type", [b"MOD ", b"HAK ", b"ERF "])
def test_erf_accepts_supported_container_types(tmp_path, file_type):
    archive = ErfArchive(write_erf(tmp_path, build_erf(file_type=file_type)))

    assert archive.file_type == file_type.decode("ascii")
    assert archive.resources == []


@pytest.mark.parametrize(("file_type", "version"), [
    (b"SAV ", b"V1.0"),
    (b"MOD ", b"V1.1"),
])
def test_erf_rejects_unsupported_type_or_version(tmp_path, file_type, version):
    path = write_erf(tmp_path, build_erf(file_type=file_type, version=version))

    with pytest.raises(Err, match="ERF|version"):
        ErfArchive(path)


def test_erf_rejects_truncated_header(tmp_path):
    path = write_erf(tmp_path, b"MOD V1.0")

    with pytest.raises(Err, match="truncated|header"):
        ErfArchive(path)


def test_erf_rejects_key_table_offset_outside_file(tmp_path):
    data = bytearray(build_erf([("module", 2014, b"ifo")]))
    struct.pack_into("<I", data, 24, len(data) + 1)

    with pytest.raises(Err, match="offset|table"):
        ErfArchive(write_erf(tmp_path, data))


def test_erf_rejects_resource_range_outside_file(tmp_path):
    data = bytearray(build_erf([("module", 2014, b"ifo")]))
    resource_table_offset = struct.unpack_from("<I", data, 28)[0]
    struct.pack_into("<II", data, resource_table_offset, len(data) - 1, 20)

    with pytest.raises(Err, match="resource|range|offset"):
        ErfArchive(write_erf(tmp_path, data))


def test_erf_rejects_key_resource_id_mismatch(tmp_path):
    data = bytearray(build_erf([("module", 2014, b"ifo")]))
    struct.pack_into("<I", data, 160 + 16, 1)

    with pytest.raises(Err, match="resource ID"):
        ErfArchive(write_erf(tmp_path, data))


def test_erf_rejects_giant_entry_count_before_reading_tables(tmp_path):
    data = bytearray(build_erf())
    struct.pack_into("<I", data, 16, 0xFFFFFFFF)

    with pytest.raises(Err, match="entries|count|limit"):
        ErfArchive(write_erf(tmp_path, data))


def test_erf_rejects_resource_data_overlapping_header(tmp_path):
    data = bytearray(build_erf([("module", 2014, b"ifo")]))
    resource_table_offset = struct.unpack_from("<I", data, 28)[0]
    struct.pack_into("<II", data, resource_table_offset, 0, 3)

    with pytest.raises(Err, match="resource|overlap|range"):
        ErfArchive(write_erf(tmp_path, data))


def test_erf_resource_extraction_reports_missing_and_ambiguous_names(tmp_path):
    path = write_erf(tmp_path, build_erf([
        ("same", 2014, b"one"),
        ("same", 2014, b"two"),
    ]))
    archive = ErfArchive(path)

    with pytest.raises(Err, match="ambiguous"):
        archive.extract_resource("same", 2014)
    with pytest.raises(Err, match="not found"):
        archive.extract_resource("missing", 2014)


def test_inspect_module_reads_name_ordered_haks_and_custom_tlk(tmp_path):
    module = build_module_erf(tmp_path, build_module_gff("A Module", ["basehak", "patchhak"], "custom"))

    info = inspect_module(module)

    assert info == {"name": "A Module", "haks": ["basehak", "patchhak"], "custom_tlk": "custom"}


def test_inspect_module_handles_empty_hak_list_and_missing_tlk(tmp_path):
    module = build_module_erf(tmp_path, build_module_gff("Empty", [], None))

    assert inspect_module(module) == {"name": "Empty", "haks": [], "custom_tlk": None}


def test_inspect_module_supports_legacy_single_hak_field(tmp_path):
    module = build_module_erf(tmp_path, build_module_gff("Old Module", None, legacy_hak="oldhak"))

    assert inspect_module(module)["haks"] == ["oldhak"]


def test_inspect_module_rejects_missing_module_ifo(tmp_path):
    module = write_erf(tmp_path, build_erf([("readme", 10, b"text")]))

    with pytest.raises(Err, match="module.ifo"):
        inspect_module(module)


def test_inspect_module_rejects_wrong_gff_version(tmp_path):
    module = build_module_erf(tmp_path, build_module_gff(version=b"V4.0"))

    with pytest.raises(Err, match="GFF|version"):
        inspect_module(module)


def test_inspect_module_rejects_invalid_gff_root_marker(tmp_path):
    gff = bytearray(build_module_gff())
    struct.pack_into("<I", gff, 56, 0)
    module = build_module_erf(tmp_path, gff)

    with pytest.raises(Err, match="root structure"):
        inspect_module(module)


def test_inspect_module_rejects_gff_offset_outside_file(tmp_path):
    gff = bytearray(build_module_gff())
    struct.pack_into("<I", gff, 8, len(gff) + 1)
    module = build_module_erf(tmp_path, gff)

    with pytest.raises(Err, match="GFF|range|offset"):
        inspect_module(module)


@pytest.mark.parametrize("count_offset", [12, 20, 28])
def test_inspect_module_rejects_giant_gff_table_counts(tmp_path, count_offset):
    gff = bytearray(build_module_gff())
    struct.pack_into("<I", gff, count_offset, 0xFFFFFFFF)
    module = build_module_erf(tmp_path, gff)

    with pytest.raises(Err, match="GFF|count|limit"):
        inspect_module(module)


def test_inspect_module_rejects_corrupt_gff_string_offset(tmp_path):
    gff = bytearray(build_module_gff())
    fields_offset = struct.unpack_from("<I", gff, 16)[0]
    struct.pack_into("<I", gff, fields_offset + 8, 0xFFFFFFFF)
    module = build_module_erf(tmp_path, gff)

    with pytest.raises(Err, match="GFF|field|offset|range"):
        inspect_module(module)


def test_inspect_module_accepts_cresref_with_one_byte_length(tmp_path):
    module = build_module_erf(tmp_path, build_module_gff(resref="scriptname"))

    assert inspect_module(module)["name"] == "Test Module"


def test_inspect_module_rejects_cresref_longer_than_16_bytes(tmp_path):
    gff = bytearray(build_module_gff(resref="scriptname"))
    field_offset = struct.unpack_from("<I", gff, 16)[0]
    data_offset = struct.unpack_from("<I", gff, 32)[0]
    resref_offset = struct.unpack_from("<I", gff, field_offset + 2 * 12 + 8)[0]
    gff[data_offset + resref_offset] = 17
    module = build_module_erf(tmp_path, gff)

    with pytest.raises(Err, match="ResRef.*16-character"):
        inspect_module(module)


def test_inspect_module_rejects_giant_gff_list_count(tmp_path):
    gff = bytearray(build_module_gff(haks=[]))
    list_indices_offset = struct.unpack_from("<I", gff, 48)[0]
    struct.pack_into("<I", gff, list_indices_offset, 0xFFFFFFFF)
    module = build_module_erf(tmp_path, gff)

    with pytest.raises(Err, match="GFF list count"):
        inspect_module(module)


@pytest.mark.parametrize("depth", [65])
def test_inspect_module_rejects_excessive_gff_nesting(tmp_path, depth):
    module = build_module_erf(tmp_path, build_nested_gff(depth))

    with pytest.raises(Err, match="nesting exceeds"):
        inspect_module(module)


def test_inspect_module_rejects_gff_reference_cycle(tmp_path):
    module = build_module_erf(tmp_path, build_nested_gff(1))
    data = bytearray(module.read_bytes())
    gff_offset = struct.unpack_from("<I", data, 160 + 24)[0]
    list_indices_offset = struct.unpack_from("<I", data, gff_offset + 48)[0]
    struct.pack_into("<I", data, gff_offset + list_indices_offset + 4, 0)
    module.write_bytes(data)

    with pytest.raises(Err, match="cyclic"):
        inspect_module(module)


def test_module_requirements_checks_installation_and_alias_directories(tmp_path):
    user_dir = tmp_path / "user"
    (user_dir / "hak").mkdir(parents=True)
    (user_dir / "hak" / "Base.HAK").write_bytes(b"")
    alias_dir = tmp_path / "custom-tlk"
    alias_dir.mkdir()
    (alias_dir / "Custom.TLK").write_bytes(b"")

    result = module_requirements(
        {"haks": ["base", "missing"], "custom_tlk": "custom"},
        user_dir,
        {"tlk": str(alias_dir)},
    )

    assert result == [
        {"kind": "HAK", "name": "base", "installed": True},
        {"kind": "HAK", "name": "missing", "installed": False},
        {"kind": "TLK", "name": "custom", "installed": True},
    ]


def test_module_requirements_rejects_invalid_alias_configuration(tmp_path):
    with pytest.raises(Err, match="alias"):
        module_requirements({"haks": ["base"]}, tmp_path, ["not", "a", "mapping"])


def test_module_requirements_bounds_directory_scan(tmp_path, monkeypatch):
    from nwnmods import erf as erf_module

    hak_dir = tmp_path / "hak"
    hak_dir.mkdir()
    (hak_dir / "unrelated-a.hak").write_bytes(b"")
    (hak_dir / "unrelated-b.hak").write_bytes(b"")
    monkeypatch.setattr(erf_module, "MAX_REQUIREMENT_DIR_ENTRIES", 1)

    with pytest.raises(Err, match="Too many entries"):
        module_requirements({"haks": ["missing"]}, tmp_path)


def test_cli_inspect_reports_module_requirements(tmp_path, monkeypatch, capsys):
    user_dir = tmp_path / "user"
    (user_dir / "hak").mkdir(parents=True)
    (user_dir / "hak" / "base.hak").write_bytes(b"")
    module = build_module_erf(tmp_path, build_module_gff("CLI Module", ["base", "missing"], "custom"))
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")

    nwnmods.cli(["--user", str(user_dir), "inspect", str(module)])

    output = capsys.readouterr().out
    assert "Module: CLI Module" in output
    assert "HAK base: INSTALLED" in output
    assert "HAK missing: MISSING" in output
    assert "TLK custom: MISSING" in output


def test_gui_exposes_module_inspector_button_and_report(tmp_path):
    source = (Path(nwnmods.__file__).parent / "gui.py").read_text(encoding="utf-8")

    assert 'text="Inspect Module...", command=self.inspect_module_ui' in source
    assert "def inspect_module_ui(self):" in source
    assert "Module requirements" in source


def build_hak(tmp_path, name, entries):
    path = tmp_path / f"{name}.hak"
    path.write_bytes(build_erf(entries, file_type=b"HAK "))
    return path


def test_hak_conflicts_first_hak_wins_in_both_input_orders(tmp_path, monkeypatch):
    from nwnmods.erf import ErfArchive as archive_type

    first = build_hak(tmp_path, "first", [("shared", 2012, b"one"), ("oneonly", 10, b"1")])
    second = build_hak(tmp_path, "second", [("shared", 2012, b"two"), ("twoonly", 10, b"2")])
    monkeypatch.setattr(archive_type, "extract_resource",
                        lambda *args, **kwargs: pytest.fail("hak payload must not be extracted"))

    forward = hak_conflicts([first, second])
    reverse = hak_conflicts([second, first])

    assert forward["conflicts"] == [{
        "resref": "shared", "restype": 2012, "winner": "first", "owners": ["first", "second"],
        "shadowed": ["second"],
    }]
    assert reverse["conflicts"] == [{
        "resref": "shared", "restype": 2012, "winner": "second", "owners": ["second", "first"],
        "shadowed": ["first"],
    }]
    assert forward["haks"] == [
        {"name": "first", "resources": 2, "conflicts_won": 1, "conflicts_lost": 0},
        {"name": "second", "resources": 2, "conflicts_won": 0, "conflicts_lost": 1},
    ]


def test_hak_conflicts_reports_no_overlap(tmp_path):
    first = build_hak(tmp_path, "first", [("alpha", 2012, b"one")])
    second = build_hak(tmp_path, "second", [("beta", 2012, b"two")])

    result = hak_conflicts([first, second])

    assert result["conflicts"] == []
    assert [hak["resources"] for hak in result["haks"]] == [1, 1]


def test_hak_conflicts_accepts_module_path_and_resolves_haks_from_install(tmp_path):
    user_dir = tmp_path / "user"
    hak_dir = user_dir / "hak"
    hak_dir.mkdir(parents=True)
    build_hak(hak_dir, "first", [("shared", 2012, b"one")])
    build_hak(hak_dir, "second", [("shared", 2012, b"two")])
    module = build_module_erf(tmp_path, build_module_gff("Conflict Module", ["first", "second"]))

    result = hak_conflicts(module, user_dir)

    assert result["conflicts"][0]["winner"] == "first"
    assert result["conflicts"][0]["shadowed"] == ["second"]


def test_hak_conflicts_resolves_hak_names_through_aliases(tmp_path):
    hak_dir = tmp_path / "hak-alias"
    hak_dir.mkdir()
    build_hak(hak_dir, "first", [("shared", 2012, b"one")])

    result = hak_conflicts(["first"], tmp_path / "user", {"hak": str(hak_dir)})

    assert result["haks"][0]["name"] == "first"
    assert result["haks"][0]["resources"] == 1


def test_hak_conflicts_rejects_corrupt_hak(tmp_path):
    corrupt = tmp_path / "broken.hak"
    corrupt.write_bytes(b"not an ERF container")

    with pytest.raises(Err, match="header|ERF"):
        hak_conflicts([corrupt])


def test_cli_hak_conflicts_reports_winner_for_direct_hak_paths(tmp_path, capsys):
    first = build_hak(tmp_path, "first", [("shared", 2012, b"one")])
    second = build_hak(tmp_path, "second", [("shared", 2012, b"two")])

    nwnmods.cli(["hak-conflicts", str(first), str(second)])

    output = capsys.readouterr().out
    assert "first listed hak wins" in output
    assert "shared (type 2012): first wins; shadowed: second" in output


def test_cli_hak_conflicts_accepts_module_path_and_selected_install(tmp_path, monkeypatch, capsys):
    user_dir = tmp_path / "user"
    hak_dir = user_dir / "hak"
    hak_dir.mkdir(parents=True)
    build_hak(hak_dir, "first", [("shared", 2012, b"one")])
    build_hak(hak_dir, "second", [("shared", 2012, b"two")])
    module = build_module_erf(tmp_path, build_module_gff("Conflict", ["first", "second"]))
    monkeypatch.setattr(config_module, "CFG", tmp_path / "config.json")

    nwnmods.cli(["--user", str(user_dir), "hak-conflicts", str(module)])

    assert "shared (type 2012): first wins; shadowed: second" in capsys.readouterr().out


def test_gui_exposes_sortable_hak_conflict_details():
    class FakeTree:
        def __init__(self):
            self.order = ["b", "a"]
            self.rows = {"a": {"resref": "alpha"}, "b": {"resref": "beta"}}
            self.commands = {}

        def get_children(self, _parent=""):
            return list(self.order)

        def set(self, item, column):
            return self.rows[item][column]

        def move(self, item, _parent, index):
            self.order.remove(item)
            self.order.insert(index, item)

        def heading(self, column, **kwargs):
            self.commands[column] = kwargs["command"]

    tree = FakeTree()
    _sort_treeview(tree, "resref")
    assert tree.order == ["a", "b"]
    tree.commands["resref"]()
    assert tree.order == ["b", "a"]

    source = (Path(nwnmods.__file__).parent / "gui.py").read_text(encoding="utf-8")
    assert 'text="HAK Conflicts...", command=self.hak_conflicts_ui' in source
    assert "def hak_conflicts_ui(self):" in source
    assert "Shadowed by" in source