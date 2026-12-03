"""Read-only diagnostic graph of exact-build Catalog bytes. Fail closed on identity mismatch."""
from collections import defaultdict, deque, Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

ROOTS = (
    "Microsoft.VisualStudio.Product.BuildTools",
    "Microsoft.VisualStudio.Workload.VCTools",
    "Microsoft.Component.MSBuild",
    "Microsoft.VisualStudio.Component.VC.14.44.17.14.x86.x64",
    "Microsoft.VisualStudio.Component.Windows11SDK.22621",
)


def parts(version):
    return tuple(map(int,version.split(".")))


def version_ok(version, spec):
    if not spec:
        return True
    if spec[0] not in "[(":
        return version == spec
    lo, hi = (spec[1:-1].split(",")+[""])[:2]
    if "," not in spec:
        return version == lo
    current = parts(version)
    return (not lo or current>parts(lo) or (spec[0]=="[" and current==parts(lo))) and (
            not hi or current<parts(hi) or (spec[-1]=="]" and current==parts(hi)))


def graph(packages):
    index=defaultdict(list)
    for item in packages:
        index[item["id"].casefold()].append(item)
    seen, edges, issues = {}, [], []
    queue = deque((None,name,{}) for name in ROOTS)
    while queue:
        parent, name, spec = queue.popleft()
        if isinstance(spec,str):
            spec={"version":spec}
        target=spec.get("id",name)
        relation={"from":parent,"target":target,"constraint":spec}
        if (spec.get("type","Required").casefold() in {"recommended","optional"}
                or spec.get("chip","x64").lower() in {"arm64","arm"}):
            edges.append({**relation,"decision":"EXCLUDED"})
            continue
        if any(c.casefold() not in {p.casefold() for p in ROOTS} for c in spec.get("when",[])):
            edges.append({**relation,"decision":"CONDITIONAL_NOT_EXPANDED"})
            continue
        matching=[]
        for pkg in index[target.casefold()]:
            if (pkg.get("language","en-US").lower() in {"en-us","neutral"}
                    and pkg.get("chip","neutral").lower() in {"x64","x86","neutral"}
                    and pkg.get("productArch","neutral").lower() in {"x64","x86","neutral"}
                    and pkg.get("machineArch","neutral").lower() in {"x64","neutral"}
                    and version_ok(pkg["version"],spec.get("version",""))):
                matching.append(pkg)
        if not matching:
            issues.append({**relation,"decision":"UNRESOLVED"})
        edges.append({**relation,"decision":"CANDIDATES","count":len(matching)})
        for pkg in matching:
            key=tuple(pkg.get(k) for k in ("id","version","chip","language","machineArch","productArch"))
            if key in seen:
                continue
            seen[key]={k:pkg[k] for k in ("id","version","type","chip","language","machineArch","productArch","payloads") if k in pkg}
            for child, constraint in pkg.get("dependencies",{}).items():
                queue.append((pkg["id"],child,constraint))
    return {"candidateNodes":list(seen.values()),"edges":edges,"unresolved":issues,
            "edgeSummary":dict(Counter(e["decision"] for e in edges))}


def main(folder,stage):
    channel=json.loads((folder/"channel.json").read_bytes())
    channel_build=channel["info"]["buildVersion"]
    assert channel_build=="17.14.37906.3"
    catalog_row=next(i for i in channel["channelItems"] if i["id"]=="Microsoft.VisualStudio.Manifests.VisualStudio")
    assert catalog_row["version"]==channel_build
    expected=next(i for i in catalog_row["payloads"] if i["fileName"]=="VisualStudio.vsman")
    raw=(folder/"catalog-identity.vsman").read_bytes()
    received={"size":len(raw),"sha256":sha256(raw).hexdigest()}
    if received == {k:expected[k] for k in ("size","sha256")}:
        raise ValueError("Unexpected catalog behavior. Independent trust policy review required.")
    catalog=json.loads(raw)
    assert catalog["info"]["buildVersion"]==channel_build
    inspected=graph(catalog["packages"])
    stale=folder/"catalog.vsman"
    assert stale.read_bytes()==raw
    report={"status":"BLOCKED_CATALOG_CHANNEL_INTEGRITY_MISMATCH","requestedComponents":list(ROOTS[1:]),
            "build":channel_build,"locale":"en-US","catalogPublished":expected,"catalogReceived":received,
            "independentIdentityEncodingFetchMatches":True,"finalComponents":None,"installationAuthorized":False,
            "graphTrust":"UNTRUSTED_DIAGNOSTIC_CANDIDATE_SUPERSET","graph":inspected}
    (stage/"FINAL-TOOLCHAIN-COMPONENT-LOCK.json").write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")
    print(len(inspected["candidateNodes"]), inspected["edgeSummary"],len(inspected["unresolved"]))


if __name__=="__main__":
    main(*(Path(arg) for arg in sys.argv[1:]))
