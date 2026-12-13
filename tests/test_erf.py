import struct

import pytest

from nwnmods import Err
from nwnmods.erf import ErfArchive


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