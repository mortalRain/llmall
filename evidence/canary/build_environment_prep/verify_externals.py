"""Read, hash and validate the pinned PCbuild inputs without build or network activity."""
import argparse
from hashlib import file_digest, sha1, sha256
import json
from pathlib import Path
import re
import stat
import sys
import unicodedata
from zipfile import ZipFile


LOCK = {
    "bzip2-1.0.8": ("cpython-source-deps", "05301997b2f9590f49c672cf3dfd3d3dfa7ad521", "44b15bede52b32f8673a2976621a847258b041243c003e30f4d9a05214785fe5", "_bz2", "bzip2 license"),
    "sqlite-3.49.1.0": ("cpython-source-deps", "cb7a3997059739fe9c63b2819aeda7c6907510ef", "586fe469463f5b27b749f9eef1938baa8e8a12030341e96160a371356c2d6759", "_sqlite3", "SQLite public-domain dedication"),
    "xz-5.2.5": ("cpython-source-deps", "c6bc0c612605622aaef101a33a751f9de2ecc193", "d99882a8f9fd48be0e605e27e3c077e5eaab370f6f52ebcc8ff754480ffdf0bc", "_lzma", "See COPYING and component-specific notices"),
    "zlib-1.3.1": ("cpython-source-deps", "4dc98e1909830e2bdc2a9cc2236e3c5d5037335b", "39d867c083ebc37c77cf03a442f87c0f83db006eb64343bd4a19f1c84c26f50c", "zlib", "Zlib license"),
    "libffi-3.4.4": ("cpython-bin-deps", "94cb9a1c7feb608adf2b9f8fe2dbd6925ffbf90d", "6b0f53490e0dd958708bff32df689cf2163c214147fcb8edb76a403fa6a877ca", "_ctypes", "MIT"),
    "openssl-bin-3.0.16.2": ("cpython-bin-deps", "1174fd43d858425c345b16d631716fb98ba492ea", "b741fd1411a36cb899fee2c39b70a4492f4bc1c6e2301d67df32e9754118a63b", "_ssl, _hashlib", "Apache License 2.0"),
}
DEVICE = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.I)


def safe_relative(path):
    parts = path.split("/")
    if any(not n or n in {".", ".."} or DEVICE.match(n) or n.endswith((" ", "."))
           or any(ord(c) < 32 or c in '\\:*?"<>|' for c in n) for n in parts):
        raise ValueError(f"unsafe path: {path}")
    return parts


def archive_files(archive, root):
    observed = set()
    result = {}
    for info in archive.infolist():
        if not info.filename.startswith(root + "/"):
            raise ValueError("unexpected archive root")
        relative = info.filename.removeprefix(root+"/").removesuffix("/")
        if not relative and info.is_dir():
            continue
        safe_relative(relative)
        equivalent = unicodedata.normalize("NFC", relative).casefold()
        if equivalent in observed:
            raise ValueError(f"duplicate path: {relative}")
        observed.add(equivalent)
        kind = stat.S_IFMT(info.external_attr >> 16)
        if kind not in {0, stat.S_IFREG, stat.S_IFDIR} or info.external_attr & 0x400:
            raise ValueError(f"unexpected archived entry type: {relative}")
        if not info.is_dir():
            result[relative] = info
    if archive.testzip() is not None:
        raise ValueError("archive CRC failed")
    return result


def checked_archive(tag, spec, directory, evidence):
    repo, commit, expected_sha, purpose, license_name = spec
    meta = json.loads((evidence / f"{tag}.github.json").read_bytes())
    if (meta["repo"], meta["tag"], meta["sha"], meta["commit"]["sha"]) != (repo, tag, commit, commit):
        raise ValueError("upstream metadata does not match the lock")
    ref = meta["tagRecord"]["object"]
    resolved = meta["annotated"]["object"]["sha"] if ref["type"] == "tag" else ref["sha"]
    if resolved != commit or meta["tree"]["truncated"] or meta["tree"]["sha"] != meta["commit"]["tree"]["sha"]:
        raise ValueError("repository commit, tag and tree mismatch")
    expected = {row["path"]: row for row in meta["tree"]["tree"] if row["type"] == "blob"}
    if any(row["mode"] not in {"100644", "100755"} for row in expected.values()):
        raise ValueError("non-regular Git tree member")
    path = directory / f"{tag}.zip"
    with path.open("rb") as stream:
        actual = file_digest(stream, "sha256").hexdigest()
    if actual != expected_sha:
        raise ValueError(f"archive SHA-256 mismatch: {tag}")
    manifest = {}
    with ZipFile(path) as archive:
        members = archive_files(archive, f"{repo}-{commit}")
        if set(members) != set(expected):
            raise ValueError("archive does not exactly cover Git blobs")
        for name, item in members.items():
            value = archive.read(item)
            blob = sha1(b"blob " + str(len(value)).encode() + b"\0" + value).hexdigest()
            if blob != expected[name]["sha"]:
                raise ValueError(f"git blob mismatch: {name}")
            manifest[name] = {"bytes": len(value), "sha256": sha256(value).hexdigest()}
    verify = meta["commit"]["verification"]
    tag_verification = (meta["annotated"] or {}).get("verification")
    return {"tag": tag, "repo": f"https://github.com/python/{repo}", "commit": commit,
            "tree": meta["tree"]["sha"], "tagType": ref["type"], "tagSignature": tag_verification,
            "commitSignature": {"githubVerified": verify["verified"], "reason": verify["reason"]},
            "url": f"https://codeload.github.com/python/{repo}/zip/{commit}",
            "sha256": actual, "bytes": path.stat().st_size, "fileCount": len(manifest),
            "licensing": license_name, "licenseFiles": [n for n in manifest
                if re.search(r"(?:^|/)(?:license|copying|notice|copyright)(?:$|[_.-])", n, re.I)],
            "purpose": purpose, "files": manifest}


def deny_network(event, _args):
    if event in {"socket.connect", "socket.connect_ex", "socket.getaddrinfo"}:
        raise RuntimeError("network access forbidden during verification")


def main(args):
    sys.addaudithook(deny_network)
    rows = [checked_archive(tag, spec, args.archives, args.evidence) for tag, spec in LOCK.items()]
    output = {"status": "HASH_VERIFIED_SIGNATURE_POLICY_SEPARATE", "network": "DENIED",
              "archiveCount": len(rows), "filesChecked": sum(r["fileCount"] for r in rows),
              "archives": rows}
    args.output.write_text(json.dumps(output, indent=2) + "\n", encoding="utf8")
    print(f"{len(rows)} exact ZIPs, {output['filesChecked']} Git blobs, and SHA-256 verified offline")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archives", type=Path)
    parser.add_argument("evidence", type=Path)
    parser.add_argument("output", type=Path)
    main(parser.parse_args())
