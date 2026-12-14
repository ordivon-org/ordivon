"""Opt-in private systemd test. Never expose the real provider/service to this manager."""
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile
from time import monotonic,sleep
SRC=Path(__file__).resolve().parents[2]/"providers"/"gluetun"
sys.path.insert(0,str(SRC))
from native_generation import GenerationStore
unit=(SRC/"systemd"/"network-v2-gluetun-owned-reconcile.service").read_text()
post,= [l for l in unit.splitlines() if l.startswith("ExecStartPost=")]
assert post=="ExecStartPost=/usr/bin/python3 /usr/local/libexec/network-v2/gluetun-native/native_generation.py --recover"
inert=b'''import fcntl,json,os,pathlib
fd=int(os.environ["ORDIVON_GLUE_RELEASE_LOCK_FD"])
assert os.path.samestat(os.fstat(fd),os.stat("/run/network-v2-gluetun-native-release.lock"))
with open("/run/network-v2-gluetun-native-release.lock","a+b") as competing:
 try: fcntl.flock(competing,fcntl.LOCK_EX|fcntl.LOCK_NB)
 except BlockingIOError: blocked=True
 else: raise RuntimeError("publisher crossed live reader")
p=pathlib.Path(__file__).resolve()
name=(p.parent/"config/id.txt").read_text()
pending=pathlib.Path("/witness/unresolved-put").read_text()
pathlib.Path("/witness/receipt.json").write_text(json.dumps({"generation":p.parent.name,"tag":name,"conflicting_publish_blocked":blocked,"pending":pending}))
'''
with tempfile.TemporaryDirectory(prefix="ordivon-installer-real-timer-",dir="/tmp") as d:
 root=Path(d);store=GenerationStore(root/"release",root/"staging.lock"); etc=root/"etc";units=etc/"systemd/system";units.mkdir(parents=True)
 (etc/"os-release").write_text("ID=ordivon-timer-test\nNAME=Ordivon-Timer-Test\n")
 (etc/"machine-id").write_text("72992dce77ba4203ab47ad3c73a0d19f\n")
 (units/"proof.target").write_text("[Unit]\nDefaultDependencies=no\nWants=proof.timer\n")
 (units/"proof.timer").write_text("[Unit]\nDefaultDependencies=no\n[Timer]\nOnActiveSec=350ms\nAccuracySec=25ms\nUnit=proof.service\n")
 (units/"proof.service").write_text("[Unit]\nDefaultDependencies=no\n[Service]\nType=oneshot\nExecStart=/usr/bin/true\n"+post+"\nExecStartPost=/usr/bin/systemctl --no-block exit\n")
 a=store.stage({"native_switch.py":inert,"config/id.txt":b"old"})
 b=store.stage({"native_switch.py":inert,"config/id.txt":b"new"})
 shutil.copyfile(SRC/"native_generation.py",store.root/"native_generation.py")
 (root/"unresolved-put").write_text("must stay outside release")
 result=[]
 for want,token in [("old",a),("new",b),("old",a)]:
  store.activate(token)
  (root/"receipt.json").unlink(missing_ok=True)
  args=["/usr/bin/bwrap","--unshare-all","--as-pid-1","--die-with-parent","--new-session","--tmpfs","/run","--tmpfs","/tmp","--proc","/proc","--dev","/dev","--dir","/sys","--ro-bind","/usr","/usr","--ro-bind",str(etc),"/etc","--bind",d,"/witness","--ro-bind",str(store.root),"/usr/local/libexec/network-v2/gluetun-native","--symlink","usr/lib","/lib","--symlink","usr/lib","/lib64","--symlink","usr/bin","/bin","--symlink","usr/bin","/sbin","--setenv","container","bwrap","/usr/lib/systemd/systemd","--system","--unit=proof.target","--log-target=console","--log-level=warning"]
  p=subprocess.run(args,capture_output=True,text=True,timeout=14)
  assert p.returncode==0,(p.returncode,p.stderr[-1200:])
  rec=json.loads((root/"receipt.json").read_bytes())
  assert rec=={"generation":token,"tag":want,"conflicting_publish_blocked":True,"pending":"must stay outside release"}, rec
  result.append(rec)
 print(json.dumps({"status":"PASS","receipts":result,"actual_launcher":True,"provider_effects":0},sort_keys=True))
