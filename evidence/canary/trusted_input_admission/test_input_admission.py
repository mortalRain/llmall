import io
from zipfile import ZipFile

import pytest

from compare_inputs import compare, member_path, read_zip
from catalog_candidates import graph, version_ok
from inspect_coff import imports


@pytest.mark.parametrize("path", ["r/../outside","r/aux.txt","r/a:b","r/x\\y","r/a."])
def test_windows_archive_path_refusal(path):
    with pytest.raises(ValueError, match="unsafe path"):
        member_path(path, "r", set())


def test_zip_case_collision(tmp_path):
    path = tmp_path/"case.zip"
    with ZipFile(path, "w") as stream:
        stream.writestr("r/Input", b"one")
        stream.writestr("r/input", b"two")
    with pytest.raises(ValueError, match="duplicate path"):
        read_zip(path,"r")


def test_eol_comparison_keeps_original_hashes():
    result=compare({"file.c":b"a\r\n"},{"file.c":b"a\n"},"xz")["rows"][0]
    assert result["category"]=="EOL_ONLY"
    assert result["candidate"]!=result["upstream"]


def test_catalog_pin_filters_ranges():
    assert version_ok("17.14.5", "[17.0,18.0)")
    assert not version_ok("18.0", "[17.0,18.0)")


def test_catalog_excludes_optional_edges():
    node={"id":"Microsoft.Component.MSBuild","version":"17","dependencies":{"other":{"type":"Optional"}}}
    assert any(edge["decision"]=="EXCLUDED" for edge in graph([node])["edges"])


def test_truncated_coff_archive_refused():
    with pytest.raises(AssertionError):
        imports(b"!<arch>\ntruncated")
