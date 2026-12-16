"""From the reviewed Fleet root, construct a fully synthetic signed graph and verify it."""
from pathlib import Path
import os, sys, tempfile, io, json, gzip, base64, hashlib, lzma
from pytest import MonkeyPatch
sys.path.insert(0,str(Path("tests").resolve()))
from test_nas_archive import example,HEAD,SHA,custody
from aio_fleet.evidence_store import EvidenceStore
out=Path(__file__).parent
with tempfile.TemporaryDirectory(dir=out) as d, MonkeyPatch.context() as patch:
    s,repo,key,pin,a,b,sign,source=example(Path(d),patch)
    graph=custody.bundle._document(s,pin)
    def entry(k,n):
        raw=s.verify(k,n).read_bytes()
        try: return raw.decode()
        except UnicodeDecodeError: return [base64.b64encode(raw).decode()]
    docs=[entry(*p) for p in [pin,*graph['objects']]]
    data=json.dumps([key,pin,a,b,docs],separators=(',',':')).encode()
    (out/"fixture").write_bytes(data)
    print(len(docs),len(data),len(gzip.compress(data)),len(lzma.compress(data)))
    custody.verify_material(s,repo,key,pin,SHA,42,a)
