"""Verify the official tarball and its published SPDX without extracting or executing it."""
import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import tarfile


ROOT = "Python-3.12.16"
PIN = "b5796915dc45ff745cfb4e990a7e7c93d6f546328a102ce31448d69ebc37575c"
CONTROL_FILES = {
    "Include/patchlevel.h", "PCbuild/readme.txt", "PCbuild/build.bat", "PCbuild/rt.bat",
    "PCbuild/get_externals.bat", "PCbuild/get_external.py", "PCbuild/find_msbuild.bat",
    "PCbuild/python.props", "PCbuild/pcbuild.proj", "PC/layout/main.py", "PC/layout/support/options.py",
}
DEVICE_NAME = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.I)


def safe_parts(name):
    parts = name.split("/")
    if parts[0] != ROOT or any(
        part in {"", ".", ".."} or part.endswith((" ", ".")) or DEVICE_NAME.match(part)
        or any(ord(ch) < 32 or ch in '\\:*?"<>|' for ch in part)
        for part in parts
    ):
        raise ValueError(f"Unsafe Windows archive path: {name!r}")
    return parts


def inspect_tar(path):
    normalized, files, directories, critical = set(), {}, set(), {}
    with tarfile.open(path, "r|xz") as archive:
        for item in archive:
            name = item.name
            safe_parts(name)
            if name.casefold() in normalized:
                raise ValueError(f"Duplicate Windows archive path: {name}")
            normalized.add(name.casefold())
            if item.isdir():
                directories.add(name)
            elif item.isfile() and not item.issparse():
                relative = name.removeprefix(ROOT + "/")
                with archive.extractfile(item) as stream:
                    if relative in CONTROL_FILES:
                        data = stream.read()
                        critical[relative] = data
                        digest = sha256(data)
                    else:
                        digest = file_digest(stream, "sha256")
                files[relative] = digest.hexdigest()
            else:
                raise ValueError(f"Archive links or special entries are forbidden: {name}")
    if ROOT not in directories or set(critical) != CONTROL_FILES:
        raise ValueError("Source release layout is incomplete")
    for path in (*directories, *(ROOT + "/" + f for f in files)):
        if path != ROOT and path.rsplit("/", 1)[0] not in directories:
            raise ValueError(f"Archive parent is not an explicit directory: {path}")
    header = critical["Include/patchlevel.h"]
    if not re.search(rb'(?m)^#define PY_VERSION\s+"3\.12\.16"\s*$', header):
        raise ValueError("CPython version marker is incorrect")
    return files, directories, critical


def check_sbom(path, files, archive_digest):
    sbom = json.loads(path.read_bytes())
    if sbom["spdxVersion"] != "SPDX-2.3" or sbom["dataLicense"] != "CC0-1.0":
        raise ValueError("Unexpected SPDX metadata")
    stored, ids = {}, {sbom["SPDXID"]}
    for file in sbom["files"]:
        digest = [c["checksumValue"] for c in file["checksums"] if c["algorithm"] == "SHA256"]
        name, label = file["fileName"], file["SPDXID"]
        if name in stored or len(digest) != 1 or label in ids:
            raise ValueError("Duplicate or missing SPDX file identity")
        stored[name] = digest[0]
        ids.add(label)
    if stored != files:
        raise ValueError("SPDX per-file SHA-256 or path mismatch")
    packages = {}
    for package in sbom["packages"]:
        label = package["SPDXID"]
        if label in ids:
            raise ValueError("Duplicate SPDX package identity")
        ids.add(label)
        packages[package["name"]] = package
    if (packages["CPython"]["versionInfo"] != "3.12.16"
            or {"algorithm": "SHA256", "checksumValue": archive_digest} not in packages["CPython"]["checksums"]):
        raise ValueError("SPDX source package does not bind the archive")
    for relation in sbom["relationships"]:
        if {relation["spdxElementId"], relation["relatedSpdxElement"]} - ids:
            raise ValueError("Unresolved SPDX relationship")
    return {
        "spdxVersion": sbom["spdxVersion"], "filesCompared": len(stored),
        "relationships": len(sbom["relationships"]), "archivePackageSha256": archive_digest,
        "packages": {name: p.get("versionInfo") for name, p in packages.items()},
    }


def main(args):
    archive = args.upstream / (ROOT + ".tar.xz")
    with archive.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    if digest != PIN:
        raise ValueError("Official source archive SHA-256 mismatch")
    files, directories, critical = inspect_tar(archive)
    result = {
        "status": "PASS", "archiveSha256": digest, "root": ROOT, "version": "3.12.16",
        "files": len(files), "directories": len(directories), "links": 0,
        "spdx": check_sbom(archive.with_suffix(".xz.spdx.json"), files, digest),
        "pcbuildSourceSha256": {p: files[p] for p in sorted(critical)},
    }
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(f"{len(files)} source/SPDX SHA-256 entries matched, {len(directories)} directories, no links")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("upstream", type=Path)
    parser.add_argument("output", type=Path)
    main(parser.parse_args())
