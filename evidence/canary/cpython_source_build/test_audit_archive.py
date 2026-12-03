"""Regression cases for the pre-extraction Windows archive safety checks."""
import io
import tarfile

import pytest

from audit_archive import ROOT, inspect_tar, safe_parts


@pytest.mark.parametrize("suffix", [
    "/../escape", "/Lib/../escape", "/Lib/.hidden/../escape", "//Library",
    "/Lib\\path", "/Lib/aux.txt", "/Lib/config.py:stream", "/Lib/ends.",
])
def test_windows_paths_refuse_ambiguous_members(suffix):
    with pytest.raises(ValueError, match="Unsafe Windows archive path"):
        safe_parts(ROOT + suffix)


def write_tar(path, entries):
    with tarfile.open(path, "w:xz") as archive:
        root = tarfile.TarInfo(ROOT)
        root.type = tarfile.DIRTYPE
        archive.addfile(root)
        for item, data in entries:
            archive.addfile(item, io.BytesIO(data) if data else None)


def test_refuses_windows_case_collisions(tmp_path):
    path = tmp_path / "source.tar.xz"
    write_tar(path, [(tarfile.TarInfo(ROOT+"/FLAG"), b""), (tarfile.TarInfo(ROOT+"/flag"), b"")])
    with pytest.raises(ValueError, match="Duplicate Windows"):
        inspect_tar(path)


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE])
def test_refuses_link_and_special_types(tmp_path, kind):
    path = tmp_path / "source.tar.xz"
    link = tarfile.TarInfo(ROOT+"/link")
    link.type = kind
    link.linkname = "../outside"
    write_tar(path, [(link, b"")])
    with pytest.raises(ValueError, match="links or special"):
        inspect_tar(path)
