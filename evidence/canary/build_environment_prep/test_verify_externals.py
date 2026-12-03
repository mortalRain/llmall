"""Negative checks for Windows archive inventories."""
import io
from zipfile import ZipFile

import pytest

from verify_externals import archive_files, safe_relative


@pytest.mark.parametrize("path", ["../escaped", "root//child", "x\\y", "bin/aux.c", "file:stream", "trailing."])
def test_unsafe_paths_rejected(path):
    with pytest.raises(ValueError, match="unsafe path"):
        safe_relative(path)


def test_windows_case_duplicate_rejected():
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("root/X.TXT", b"x")
        archive.writestr("root/x.txt", b"y")
    with ZipFile(data) as archive, pytest.raises(ValueError, match="duplicate path"):
        archive_files(archive, "root")
