"""Compare static COFF short-import records to published PE exports without running code."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys


def unpack(fmt, raw, start):
    return struct.unpack_from("<"+fmt,raw,start)


def cstring(raw, at):
    return raw[at:raw.index(b"\0",at)].decode("ascii")


def exports(raw):
    pe,=unpack("I",raw,60)
    assert raw[pe:pe+4]==b"PE\0\0"
    machine, sections, _, _, _, size, _ = unpack("HHIIIHH",raw,pe+4)
    opt=pe+24
    assert unpack("H",raw,opt)==(0x20b,)
    base=opt+size
    spans=[unpack("IIII",raw,base+i*40+8) for i in range(sections)]
    def offset(rva):
        for _, address, size, ptr in spans:
            if address<=rva<address+size:
                return ptr+rva-address
        raise ValueError(f"RVA {rva} not file-backed")
    exp, length = unpack("II",raw,opt+112)
    _,_,_,_,name,ordinal,count,names,functions,strings,indexes=unpack("IIHHIIIIIII",raw,offset(exp))
    functions_rva=unpack(f"{count}I",raw,offset(functions))
    exported={cstring(raw,offset(unpack("I",raw,offset(strings)+i*4)[0])):
              ordinal+unpack("H",raw,offset(indexes)+i*2)[0] for i in range(names)}
    return machine,cstring(raw,offset(name)),exported,{ordinal+i for i,v in enumerate(functions_rva) if v},sum(exp<=v<exp+length for v in functions_rva)


def imports(raw):
    assert raw.startswith(b"!<arch>\n")
    cursor, entries, regular = 8, [], []
    while cursor < len(raw):
        header=raw[cursor:cursor+60]
        assert len(header)==60 and header[58:]==b"\x60\n"
        name=header[:16].decode("ascii").strip()
        size=int(header[48:58])
        member=raw[cursor+60:cursor+60+size]
        if len(member)!=size:
            raise ValueError("truncated COFF archive member")
        cursor+=60+size+(size&1)
        if name in {"/","//"}:
            continue
        if not member.startswith(b"\0\0\xff\xff"):
            regular.append({"member":name,"sha256":sha256(member).hexdigest()})
            continue
        _,_,version,machine,_,length,hint,flags=unpack("HHHHIIHH",member,0)
        if version!=0 or len(member)!=20+length or member[-1]!=0:
            raise ValueError("unrecognized short import header")
        data=member[20:-1].decode("ascii").split("\0")
        kind=(flags>>2)&7
        symbol,dll=data[:2]
        query = (None if kind==0 else symbol if kind==1 else symbol.lstrip("_?@") if kind==2
                 else symbol.lstrip("_?@").split("@")[0] if kind==3 else data[2] if kind==4 else None)
        entries.append({"symbol":symbol,"lookup":query,"dll":dll,"nameType":kind,
                        "ordinalOrHint":hint,"importType":flags&3,"machine":machine})
    assert cursor==len(raw)
    return entries,regular


def main(root, prior_evidence, out):
    auth=json.loads(prior_evidence.read_text(encoding="utf-8-sig"))
    records=[]
    for tag,dllname,libname in (
        ("libffi-3.4.4","libffi-8.dll","libffi-8.lib"),
        ("openssl-bin-3.0.16.2","libcrypto-3.dll","libcrypto.lib"),
        ("openssl-bin-3.0.16.2","libssl-3.dll","libssl.lib"),
    ):
        directory=root/(tag+"-all-arch-signatures")/"amd64"
        def read(name,status):
            raw=(directory/name).read_bytes()
            matched=next(r for r in auth if (r["dependency"],r["arch"],r["file"])==(tag,"amd64",name))
            assert sha256(raw).hexdigest()==matched["sha256"] and matched["status"]==status
            return raw
        dll=read(dllname,"Valid")
        lib=read(libname,"UnknownError")
        arch,identity,functions,ordinals,forwarded=exports(dll)
        objects,regular=imports(lib)
        assert arch==0x8664 and identity.casefold()==dllname.casefold()
        unmatched=[]
        for obj in objects:
            exists=obj["ordinalOrHint"] in ordinals if obj["nameType"]==0 else obj["lookup"] in functions
            if not exists or obj["machine"]!=arch or obj["dll"].casefold()!=identity.casefold():
                unmatched.append(obj)
        records.append({"dependency":tag,"dll":identity,"lib":libname,"machine":hex(arch),
                        "dllExportNames":len(functions),"dllOrdinals":len(ordinals),"forwarded":forwarded,
                        "shortImports":len(objects),"ordinaryObjects":regular,"unmatched":unmatched,
                        "importTypes":dict(Counter(str(a["importType"]) for a in objects)),
                        "dllExportNameToOrdinal":functions,"imports":objects})
        print(libname, len(objects), len(regular), len(unmatched))
    out.write_text(json.dumps({"state":"STATIC_ONLY_LINK_AND_PUBLISHER_UNVERIFIED","artifacts":records},indent=2)+"\n",encoding="utf8")


if __name__=="__main__":
    main(*(Path(v) for v in sys.argv[1:]))
