"""Dry-stage exact owner files with native sourcecut; never install, restart or select a provider."""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

BASE = Path(__file__).resolve().parent
REFS = (
    ("resolver_capability.py","usr/local/libexec/network-v2/gateway-callback-dns-capability.py"),
    ("gateway-callback-native-dns.py","usr/local/libexec/network-v2/gateway-callback-native-dns.py"),
    ("gateway-dns-mount.candidate.conf","etc/systemd/system/ordivon-gateway.service.d/93-network-v2-callback-pair.conf"),
    ("network-v2-gateway-callback.tmpfiles.conf",
     "etc/tmpfiles.d/ordivon-network-v2-gateway-callback.conf"),
    *((p,"etc/systemd/system/"+p) for p in (
      "network-v2-gateway-callback-dns.socket","network-v2-gateway-callback-dns@.service",
      "network-v2-gateway-callback-transport.socket","network-v2-gateway-callback-transport.service")),
)
COLD_REFS = (
    ("cold-gateway.candidate.conf",
     "etc/systemd/system/ordivon-gateway.service.d/94-network-v2-callback-cold.conf"),
    ("cold-transport.candidate.conf",
     "etc/systemd/system/network-v2-gateway-callback-transport.socket.d/94-callback-cold.conf"),
    ("cold-resolver.candidate.conf",
     "etc/systemd/system/network-v2-gateway-callback-dns.socket.d/94-callback-cold.conf"),
)


def secure_dir(d):
    s=d.lstat()
    if not (stat.S_ISDIR(s.st_mode) and s.st_uid==0 and s.st_mode & 0o022 == 0):
        raise ValueError("StageAncestorNotOwned")
def trusted_file(dst,data):
    s=dst.lstat()
    return (stat.S_ISREG(s.st_mode) and s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o644
            and dst.read_bytes()==data)
def standing(classifier,stage,references=REFS):
    options=[o for src,dst in references for o in ("--file",str(BASE/src),str(stage/dst),"--mode",str(stage/dst),"0644")]
    r=subprocess.run(["/usr/bin/python","-IB",str(classifier),*options],capture_output=True,text=True,timeout=5)
    if r.returncode or r.stdout.strip() not in ("MATCH","DRIFT"):
        raise ValueError("NativeSourceCutUnavailable")
    return r.stdout.strip()
def stage(classifier,root,*,cold_start=False):
    references = REFS + COLD_REFS if cold_start else REFS
    if root.resolve()!=root or root.parent!=Path("/var/tmp") or not root.name.startswith("ordivon-"):
        raise ValueError("OnlyPrivateStageRoot")
    secure_dir(root)
    if root.stat().st_mode & 0o077:
        raise ValueError("OnlyPrivateStageRoot")
    for src, dst in references:
        p=root/dst
        for node in reversed(p.parents):
            if node.is_relative_to(root):
                node.mkdir(mode=0o755,exist_ok=True)
                secure_dir(node)
        if p.exists() or p.is_symlink():
            if not trusted_file(p,(BASE/src).read_bytes()):
                raise ValueError("ForeignStageDestination")
    before=standing(classifier,root,references)
    n=0
    added=[]
    try:
        for src,dst in references:
            target=root/dst
            data=(BASE/src).read_bytes()
            if target.exists():
                continue
            with tempfile.NamedTemporaryFile(dir=target.parent) as f:
                os.fchmod(f.fileno(),0o644)
                f.write(data);f.flush();os.fsync(f.fileno())
                inode=os.fstat(f.fileno()).st_ino
                os.link(f.name,target,follow_symlinks=False)
                added.append((target,inode,data));n+=1
        after=standing(classifier,root,references)
        if after!="MATCH":
            raise ValueError("StagedSourceCutMismatch")
    except BaseException:
        for target,inode,data in reversed(added):
            if target.exists() and target.lstat().st_ino==inode and trusted_file(target,data):
                target.unlink()
        raise
    return {"before":before,"after":after,"staged":n,"productionMutation":False}
if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--classifier",required=True,type=Path)
    p.add_argument("--stage-root",required=True,type=Path)
    p.add_argument("--cold-start", action="store_true",
                   help="include the optional no-login carrier cold-start drop-ins in the private stage")
    a=p.parse_args()
    try:
        print(json.dumps(stage(a.classifier,a.stage_root,cold_start=a.cold_start)))
    except (ValueError,OSError) as e:
        print(json.dumps({"stageRefused":str(e) if type(e) is ValueError else "StageUnavailable"}))
        raise SystemExit(1)
