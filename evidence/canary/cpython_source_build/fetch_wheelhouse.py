"""Prepare the existing exact Wheel lock; no package is installed or executed."""
from base64 import urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
import csv
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path, PurePosixPath
import re
import sys
from urllib.request import urlopen
from urllib.parse import urlsplit
from zipfile import ZipFile


def checked_wheel(item, lock, destination):
    name, version, digest = (item[k] for k in ("project", "version", "sha256"))
    filename = item["wheel"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+\.whl", filename):
        raise ValueError("Invalid wheel filename")
    if f"# Wheel: {filename}\n{name}=={version} --hash=sha256:{digest}\n" not in lock:
        raise ValueError(f"Wheel absent from frozen lock: {name}")
    source = item["releaseMetadata"]
    if source != f"https://pypi.org/pypi/{name}/{version}/json":
        raise ValueError("Bad release metadata URL")
    with urlopen(source, timeout=20) as response:
        release = json.load(response)
    matched = [row for row in release["urls"] if row["filename"] == filename
               and row["digests"]["sha256"] == digest and row["packagetype"] == "bdist_wheel"
               and not row["yanked"] and row["url"] == item["url"]]
    if len(matched) != 1 or urlsplit(item["url"]).netloc != "files.pythonhosted.org":
        raise ValueError(f"Wheel cannot be independently resolved: {name}")
    if not item["url"].startswith("https://"):
        raise ValueError("Wheel origin must use HTTPS")
    with urlopen(item["url"], timeout=30) as response:
        if urlsplit(response.geturl()).netloc != "files.pythonhosted.org":
            raise ValueError("Unexpected wheel content origin")
        raw = response.read(32_000_001)
    if len(raw) > 32_000_000 or sha256(raw).hexdigest() != digest:
        raise ValueError(f"Wheel download SHA-256 mismatch: {name}")
    with ZipFile(BytesIO(raw)) as wheel:
        names = [info.filename for info in wheel.infolist() if not info.is_dir()]
        if len(names) != len(set(names)) or wheel.testzip() is not None:
            raise ValueError(f"Wheel ZIP integrity failure: {name}")
        if any(PurePosixPath(p).is_absolute() or ".." in PurePosixPath(p).parts or "\\" in p for p in names):
            raise ValueError(f"Wheel path violation: {name}")
        record, = [p for p in names if p.endswith(".dist-info/RECORD")]
        entries = list(csv.reader(StringIO(wheel.read(record).decode())))
        if len(entries) != len(names) or {parts[0] for parts in entries} != set(names):
            raise ValueError(f"Unexpected RECORD inventory: {name}")
        for member, expected, size in entries:
            if member == record:
                if expected or size:
                    raise ValueError("RECORD self-hash is not permitted")
            else:
                data = wheel.read(member)
                actual = urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=")
                if expected != "sha256=" + actual or size != str(len(data)):
                    raise ValueError(f"Wheel archive RECORD mismatch: {name}")
    (destination / filename).write_bytes(raw)
    return {"project":name,"version":version,"filename":filename,"sha256":digest,"bytes":len(raw),
            "url":item["url"],"releaseMetadata":source,"archiveRecordEntries":len(names),"archiveRecord":"PASS"}


def main(provenance, locked, directory, output):
    origin = json.loads(provenance.read_bytes())
    records = origin["dependencies"]
    if len(records) != 38 or len({r["wheel"] for r in records}) != 38:
        raise ValueError("Expected 38 distinct locked wheels")
    lock = locked.read_text(encoding="utf8")
    directory.mkdir()
    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(executor.map(lambda item: checked_wheel(item,lock,directory), records))
    summary = {"state":"ARCHIVES_VERIFIED_INSTALL_BLOCKED","count":len(results),"installed":False,"wheels":results}
    output.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf8")
    print("38 frozen wheels reacquired and independently SHA-256 and archive RECORD verified")


if __name__ == "__main__":
    main(*(Path(p) for p in sys.argv[1:]))
