"""Compare exact source and dependency archive trees without extracting or executing them."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import stat
import sys
import tarfile
import unicodedata
from zipfile import ZipFile

DEVICE = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.I)


def member_path(path, root, seen):
    parts = path.rstrip("/").split("/")
    if parts[0] != root or any(
        p in {"", ".", ".."} or DEVICE.match(p) or p.endswith((" ", "."))
        or any(ord(c) < 32 or c in '\\:*?"<>|' for c in p) for p in parts
    ):
        raise ValueError(f"unsafe path {path!r}")
    key = unicodedata.normalize("NFC", "/".join(parts)).casefold()
    if key in seen:
        raise ValueError(f"duplicate path {path!r}")
    seen.add(key)
    return "/".join(parts[1:])


def read_tar(path, root):
    entries, seen = {}, set()
    with tarfile.open(path, "r|*") as package:
        for item in package:
            name = member_path(item.name, root, seen)
            if item.isdir():
                continue
            if not name or not item.isfile() or item.issparse():
                raise ValueError(f"forbidden source member: {item.name}")
            entries[name] = package.extractfile(item).read()
    return entries


def read_zip(path, root):
    entries, seen = {}, set()
    with ZipFile(path) as package:
        for item in package.infolist():
            name = member_path(item.filename, root, seen)
            mode = stat.S_IFMT(item.external_attr >> 16)
            if mode not in {0, stat.S_IFDIR, stat.S_IFREG} or item.external_attr & 0x400:
                raise ValueError(f"forbidden dependency member: {item.filename}")
            if item.is_dir():
                continue
            if not name:
                raise ValueError("non-directory archive root")
            entries[name] = package.read(item)
        if package.testzip() is not None:
            raise ValueError("archive CRC mismatch")
    return entries


def digest(data):
    return None if data is None else {"bytes": len(data), "sha256": sha256(data).hexdigest()}


def upstream_name(name, policy):
    tail = name.split("/", 1)[-1] if policy != "xz" else name
    if policy == "openssl" and tail == "include/applink.c":
        return ("ms/applink.c",)
    if policy == "openssl" and tail.startswith("include/openssl/") and tail.endswith(".h"):
        return (tail, tail+".in")
    if policy == "libffi" and tail.startswith("include/"):
        return (tail, "src/x86/"+tail.split("/")[-1], tail+".in")
    return (tail,) if policy != "xz" else (name,)


def compare(vendor, upstream, policy):
    results, matched = [], set()
    for name, raw in sorted(vendor.items()):
        choice = upstream_name(name, policy)
        found = next((n for n in choice if n in upstream), None)
        old = upstream.get(found)
        if found:
            matched.add(found)
        if raw == old:
            kind = "EXACT"
        elif old is not None and raw.replace(b"\r\n", b"\n") == old.replace(b"\r\n", b"\n"):
            kind = "EOL_ONLY"
        elif name.endswith((".dll", ".lib", ".pdb")):
            kind = "COMPILED_OR_LINK_ARTIFACT"
        elif found and found.endswith(".in"):
            kind = "GENERATED_HEADER_VS_TEMPLATE_UNVERIFIED"
        elif old is not None:
            kind = "CONTENT_DIFFERENCE"
        elif policy == "xz" and (name.startswith("windows/") or name.endswith((".vcxproj", ".sln", ".bat", ".def"))):
            kind = "WINDOWS_PATH_NO_UPSTREAM_COUNTERPART"
        else:
            kind = "NO_UPSTREAM_PATH_MATCH"
        facet = ("translation" if name.startswith(("po/","po4a/")) else
                 "documentation" if name.startswith("doc/") or name.startswith(("README","ChangeLog")) else
                 "windows" if name.startswith("windows/") or name.endswith((".vcxproj",".sln",".bat",".def")) else
                 "autotools_or_build_input" if name.startswith(("build-aux/","m4/","configure","Makefile","aclocal")) or name.endswith(".in") else
                 "compiled" if name.endswith((".dll",".lib",".pdb")) else "other_source_or_distribution")
        row = {"facet":facet,"path":name,"candidate":digest(raw),"upstreamPath":found,"upstream":digest(old),"category":kind}
        results.append(row)
    return {"summary":dict(Counter(r["category"] for r in results)), "candidateFiles":len(results),
            "sourceFiles":len(upstream),"rows":results,
            "upstreamOnlyPaths":sorted(set(upstream)-matched)}


def main(folder, prior, stage):
    specs = [
      ("xz","xz-5.2.5","cpython-source-deps","c6bc0c612605622aaef101a33a751f9de2ecc193",
       "xz-5.2.5.tar.xz","XZ-SOURCE-DIFF.json",480),
      ("libffi","libffi-3.4.4","cpython-bin-deps","94cb9a1c7feb608adf2b9f8fe2dbd6925ffbf90d",
       "libffi-3.4.4.tar.gz","LIBFFI-SOURCE-DIFF.json",17),
      ("openssl","openssl-bin-3.0.16.2","cpython-bin-deps","1174fd43d858425c345b16d631716fb98ba492ea",
       "openssl-3.0.16.tar.gz","OPENSSL-SOURCE-DIFF.json",511),
    ]
    for kind,name,repo,commit,src,out,total in specs:
        vendor = read_zip(prior/(name+".zip"), repo+"-"+commit)
        assert len(vendor)==total
        tar_root = src.split(".tar.",1)[0]
        tar_path = folder / ("xz-Debian.recovery" if kind == "xz" else src)
        if kind == "xz":
            assert tar_path.read_bytes() == (folder/"xz-Ubuntu.recovery").read_bytes()
        upstream = read_tar(tar_path, tar_root)
        result = compare(vendor,upstream,kind)
        result["sourceArchive"]=tar_path.name
        result["sourceArchiveDigest"]=digest(tar_path.read_bytes())
        result["vendorCommit"]=commit
        if kind=="xz":
            result["comparisonTrust"]="ORIGINAL_RELEASE_SIGNATURE_VERIFIED_VIA_MIRRORS"
            result["independentSignedTag"] = compare(vendor, read_tar(folder/"xz-tag.tar","xz-tag"),kind)
        elif kind=="libffi":
            result["comparisonTrust"]="UNSIGNED_UPSTREAM_TARBALL_DIAGNOSTIC"
        else:
            result["comparisonTrust"]="HISTORICAL_SIGNING_TIME_VERIFIED"
        (stage/out).write_text(json.dumps(result,indent=2)+"\n",encoding="utf8")
        print(kind, result["summary"], result.get("independentSignedTag",{}).get("summary"))


if __name__=="__main__":
    main(*(Path(arg) for arg in sys.argv[1:]))
