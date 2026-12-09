"""Systemd reuses one installed native Gluetun recovery consumer."""
import importlib.util
from pathlib import Path
import sys

import pytest

DIR=Path(__file__).resolve().parents[1]/"providers/gluetun"
sys.path.insert(0,str(DIR))
spec=importlib.util.spec_from_file_location("native_bundle",DIR/"native_bundle.py")
bundle=importlib.util.module_from_spec(spec)
sys.modules[spec.name]=bundle
spec.loader.exec_module(bundle)


def test_reconciler_keeps_original_native_owner_and_one_recovery_consumer():
    result=bundle.validate_source()
    assert result["nonsecretFileCount"]==11
    data=bundle.SOURCE_SVC.read_text()
    assert "ExecStartPost=/usr/bin/python3 " in data
    assert "native_generation.py --recover" in data
    assert "TimeoutStartSec=4min" in data
    assert "new WireGuard" not in data
    assert "ExecStart=/usr/bin/systemctl start network-v2-gluetun-owned.service" in data


def test_source_payload_is_installable_without_credentials_or_live_effect(tmp_path):
    assert all("auth/config.toml" not in name for name in bundle.FILES)
    assert all("private_key" not in name for name in bundle.FILES)
    dest=tmp_path/"gluetun-native"
    bundle.copy_payload(dest)
    assert bundle.verify(dest=dest,verify_systemd=False)["nonsecretFileCount"]==11
    assert (dest/"native_switch.py").is_file()
    assert (dest/"historical_observation.py").is_file()
    assert (dest/"native_selection.py").is_file()
    assert (dest/"active_observation.py").is_file()
    assert (dest/"config/exit-allowlist.json").is_file()


def test_runtime_observer_reuses_neighbor_provider_contract_in_source_and_install(tmp_path):
    import subprocess

    dest = tmp_path / "installed"
    bundle.copy_payload(dest)
    # Run module initialization in a fresh interpreter, from an unrelated
    # working directory. No live observer, provider or systemd call is made.
    code = """
import importlib
from pathlib import Path
import sys
root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(root))
observer = importlib.import_module("observe_active")
expected = root / "native_profile.py"
assert observer.NATIVE_PROFILE == expected
assert Path(observer.native.__file__).resolve() == expected
assert expected.is_file()
"""
    for root in (DIR, dest):
        subprocess.run([sys.executable, "-I", "-B", "-c", code, str(root)],
                       cwd=tmp_path, check=True, capture_output=True, timeout=10)


def test_loaded_timer_source_keeps_single_native_unit_and_minute_cadence():
    data=bundle.SOURCE_TIMER.read_text()
    assert data.count("OnCalendar=*-*-* *:*:00")==1
    assert "RandomizedDelaySec=5s" in data
    assert "AccuracySec=5s" in data
    assert "Unit=network-v2-gluetun-owned-reconcile.service" in data
    assert "OnCalendar=*-*-* *:0/2:00" not in data
    assert bundle.TIMER_NAME=="network-v2-gluetun-owned-reconcile.timer"


def test_repeated_readback_rejects_same_size_same_mtime_corruption(tmp_path):
    import os
    dest = tmp_path / "bundle"
    bundle.copy_payload(dest)
    bundle.verify(dest=dest, verify_systemd=False)
    path = dest / "quality_history.py"
    before = path.stat()
    original = path.read_bytes()
    path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(ValueError, match="mismatch"):
        bundle.verify(dest=dest, verify_systemd=False)


@pytest.mark.parametrize("relative", ["quality_history.py", "config"])
def test_readback_rejects_symlinked_payload_even_if_bytes_match(tmp_path, relative):
    import shutil
    dest = tmp_path / "bundle"
    bundle.copy_payload(dest)
    path = dest / relative
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()
    path.symlink_to(bundle.SOURCE / relative, target_is_directory=relative=="config")
    with pytest.raises(ValueError):
        bundle.verify(dest=dest, verify_systemd=False)


@pytest.mark.parametrize("target", ["service", "timer"])
@pytest.mark.parametrize("field,value", [
    ("LoadState","not-found"),
    ("FragmentPath","/tmp/unrelated.service"),
    ("DropInPaths","/tmp/override.conf"),
    ("NeedDaemonReload","yes"),
    ("NeedDaemonReload",None),
    ("LoadState","loaded\nLoadState=loaded"),
])
def test_loaded_identity_does_not_accept_unqualified_metadata(tmp_path, monkeypatch, field, value, target):
    dest = tmp_path / "bundle"
    from native_generation import GenerationStore, atomic_file
    store = GenerationStore(dest, tmp_path/"test-lock")
    token = store.stage({name:(DIR/name).read_bytes() for name in bundle.FILES})
    store.activate(token)
    atomic_file(dest/"native_generation.py", (DIR/"native_generation.py").read_bytes())
    monkeypatch.setattr(bundle,"INSTALLED_SVC",bundle.SOURCE_SVC)
    monkeypatch.setattr(bundle,"INSTALLED_TIMER",bundle.SOURCE_TIMER)
    def fake_run(*args, **kwargs):
        unit = args[2]
        if args[-1] == "ExecStartPost":
            return "ExecStartPost=" + bundle.EFFECT + " --recover"
        if args[-1] == "TimersCalendar":
            return "TimersCalendar=OnCalendar=*-*-* *:*:00"
        fields = {"LoadState":"loaded",
                  "FragmentPath":str(bundle.INSTALLED_SVC if unit==bundle.SVC_NAME else bundle.INSTALLED_TIMER),
                  "DropInPaths":"","NeedDaemonReload":"no"}
        if unit == (bundle.SVC_NAME if target == "service" else bundle.TIMER_NAME):
            if value is None:
                del fields[field]
            else:
                fields[field]=value
        return "\n".join(f"{k}={v}" for k,v in fields.items())
    monkeypatch.setattr(bundle,"run",fake_run)
    with pytest.raises(ValueError):
        bundle.verify(dest=dest)

def test_native_loaded_identity_accepts_exact_metadata_without_claiming_execution(tmp_path, monkeypatch):
    dest = tmp_path / "bundle"
    from native_generation import GenerationStore, atomic_file
    store = GenerationStore(dest, tmp_path/"test-lock")
    token = store.stage({name:(DIR/name).read_bytes() for name in bundle.FILES})
    store.activate(token)
    atomic_file(dest/"native_generation.py", (DIR/"native_generation.py").read_bytes())
    monkeypatch.setattr(bundle, "INSTALLED_SVC", bundle.SOURCE_SVC)
    monkeypatch.setattr(bundle, "INSTALLED_TIMER", bundle.SOURCE_TIMER)
    def fake_run(*args, **kwargs):
        if args[-1] == "ExecStartPost":
            return "ExecStartPost=" + bundle.EFFECT + " --recover"
        if args[-1] == "TimersCalendar":
            return "TimersCalendar=OnCalendar=*-*-* *:*:00"
        fragment = bundle.INSTALLED_SVC if args[2] == bundle.SVC_NAME else bundle.INSTALLED_TIMER
        return f"NeedDaemonReload=no\nDropInPaths=\nFragmentPath={fragment}\nLoadState=loaded"
    monkeypatch.setattr(bundle, "run", fake_run)
    monkeypatch.setattr(bundle, "read_unit_property", lambda unit, interface, prop:
        {"type":"a(sasbttttuii)", "data":[["/usr/bin/python3",
         ["/usr/bin/python3",bundle.EFFECT,"--recover"],False,0,0,0,0,0,0,0]]}
        if prop=="ExecStartPost" else {"type":"a(sst)","data":[["OnCalendar","*-*-* *:*:00",0]]})
    receipt = bundle.verify(dest=dest)
    assert receipt["loadedIdentityChecked"] is True
    assert receipt["consumerExecutionProved"] is False
    bundle.copy_payload(dest)
    assert bundle.verify(dest=dest, verify_systemd=False)["loadedIdentityChecked"] is False


@pytest.mark.parametrize("cut", range(len(bundle.FILES)+1))
def test_native_copy_interruption_is_not_complete_readback(tmp_path, monkeypatch, cut):
    """Native copy fault cut, not power-loss or atomicity proof."""
    import subprocess
    dest = tmp_path / "bundle"
    bundle.copy_payload(dest)
    for relative in bundle.FILES:
        path = dest / relative
        path.write_bytes(b"old-generation\n" + path.read_bytes())
    original_run = subprocess.run
    completed = 0
    def interrupted(*args, **kwargs):
        nonlocal completed
        if completed == cut:
            raise subprocess.CalledProcessError(1, args[0])
        result = original_run(*args, **kwargs)
        completed += 1
        return result
    with monkeypatch.context() as m:
        m.setattr(bundle.subprocess, "run", interrupted)
        if cut < len(bundle.FILES):
            with pytest.raises(subprocess.CalledProcessError):
                bundle.copy_payload(dest)
        else:
            bundle.copy_payload(dest)
    matched = sum((dest / r).read_bytes() == (bundle.SOURCE / r).read_bytes()
                  for r in bundle.FILES)
    assert matched == cut
    if cut < len(bundle.FILES):
        with pytest.raises(ValueError):
            bundle.verify(dest=dest, verify_systemd=False)
    else:
        assert bundle.verify(dest=dest, verify_systemd=False)["consumerExecutionProved"] is False


@pytest.mark.parametrize("defect", ["extra-argument","extra-command","wrong-binary","ignore-errors","extra-calendar","wrong-calendar"])
def test_loaded_contract_rejects_substring_only_match(tmp_path, monkeypatch, defect):
    dest = tmp_path / "bundle"
    from native_generation import GenerationStore, atomic_file
    store = GenerationStore(dest, tmp_path/"test-lock")
    token = store.stage({name:(DIR/name).read_bytes() for name in bundle.FILES})
    store.activate(token)
    atomic_file(dest/"native_generation.py", (DIR/"native_generation.py").read_bytes())
    monkeypatch.setattr(bundle, "INSTALLED_SVC", bundle.SOURCE_SVC)
    monkeypatch.setattr(bundle, "INSTALLED_TIMER", bundle.SOURCE_TIMER)
    row = ["/usr/bin/python3", ["/usr/bin/python3",bundle.EFFECT,"--recover"],False,0,0,0,0,0,0,0]
    commands = [row]
    calendar = [["OnCalendar","*-*-* *:*:00",0]]
    if defect == "extra-argument": row[1].append("--unexpected")
    elif defect == "extra-command": commands.append(row.copy())
    elif defect == "wrong-binary": row[0] += "-other"
    elif defect == "ignore-errors": row[2] = True
    elif defect == "extra-calendar": calendar.append(["OnCalendar","daily",0])
    elif defect == "wrong-calendar": calendar[0][1] += " UTC"
    def fake_run(*args, **kwargs):
        if args[-1] == "ExecStartPost":
            return "ExecStartPost=" + bundle.EFFECT + " --recover"
        if args[-1] == "TimersCalendar":
            return "TimersCalendar=OnCalendar=*-*-* *:*:00"
        fragment = bundle.INSTALLED_SVC if args[2] == bundle.SVC_NAME else bundle.INSTALLED_TIMER
        return f"LoadState=loaded\nFragmentPath={fragment}\nDropInPaths=\nNeedDaemonReload=no"
    monkeypatch.setattr(bundle, "run", fake_run)
    monkeypatch.setattr(bundle, "read_unit_property",
        lambda unit, interface, prop: {"type":"a(sasbttttuii)","data":commands}
        if prop=="ExecStartPost" else {"type":"a(sst)","data":calendar}, raising=False)
    with pytest.raises(ValueError):
        bundle.verify(dest=dest)


def test_full_generation_activation_corruption_and_rollback(tmp_path):
    from native_generation import GenerationStore
    root = tmp_path / "release"
    store = GenerationStore(root, tmp_path/"release.lock")
    a = store.stage({"native_switch.py":b"continuity-old","config/a.json":b"old"})
    b = store.stage({"native_switch.py":b"continuity-new","config/a.json":b"new"})
    store.activate(a)
    with store.lock(exclusive=False):
        with pytest.raises(BlockingIOError):
            with store.lock(exclusive=True):
                pytest.fail("writer crossed a live launcher")
        assert (store.snapshot()/"config/a.json").read_bytes()==b"old"
    with store.lock(exclusive=True):
        store.activate(b)
        assert (store.snapshot()/"config/a.json").read_bytes()==b"new"
        store.restore_pointer(a)
        assert (store.snapshot()/"native_switch.py").read_bytes()==b"continuity-old"
    bad=store.generations/b/"config/a.json"
    bad.chmod(0o644);bad.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="digest mismatch"):store.activate(b)
    assert store.token()==a


def test_direct_unpinned_recovery_rejected_before_any_network_calls(tmp_path):
    import subprocess
    q=subprocess.run([sys.executable,"-B",str(DIR/"native_switch.py"),"--recover"],
                     capture_output=True,text=True,timeout=4)
    assert q.returncode==1
    assert 'HOLD_UNPINNED_NATIVE_RECOVERY' in q.stdout and '"effectAttempted": false' in q.stdout


def test_manual_and_timer_recover_share_only_the_generation_launcher():
    from pathlib import Path
    units=bundle.SOURCE_SVC.read_text()
    task=(DIR/"Taskfile.yml").read_text()
    assert sum(l.strip().endswith("native_generation.py --recover") for l in units.splitlines())==1
    assert sum(l.strip().endswith("native_generation.py --recover") for l in task.splitlines())==1
    assert "native_switch.py --recover" not in units+task


@pytest.mark.parametrize("scenario", ["success","verify_failure","legacy_pending"])
def test_existing_installer_controls_timer_and_restores_preimage(tmp_path, monkeypatch, scenario):
    import json
    from native_generation import GenerationStore
    root=tmp_path/"store"; root.mkdir()
    store=GenerationStore(root, tmp_path/"publish.lock")
    unit=tmp_path/"original.service";unit.write_bytes(b"legacy service");unit.chmod(0o600)
    timer=tmp_path/"original.timer";timer.write_bytes(b"legacy timer")
    pending=tmp_path/"unresolved-put"
    old=store.stage({"native_switch.py":b"old"})
    if scenario!="legacy_pending":
        store.activate(old)
        # The existing reader accepts surrounding whitespace; establish that
        # rollback restores the original bytes and mode rather than normalizing.
        pointer=root/"active"
        pointer.write_text(" "+old+"\n")
        pointer.chmod(0o600)
    pending.write_bytes(b"unchanged provider outcome")
    monkeypatch.setattr(bundle,"DEST",root)
    monkeypatch.setattr(bundle,"INSTALLED_SVC",unit)
    monkeypatch.setattr(bundle,"INSTALLED_TIMER",timer)
    monkeypatch.setattr(bundle,"PENDING_PUT",pending)
    monkeypatch.setattr(bundle,"EFFECT_LOCK",tmp_path/"native-effects.lock")
    monkeypatch.setattr(bundle,"GenerationStore",lambda _root:store)
    monkeypatch.setattr(bundle.os,"geteuid",lambda:0)
    tracked=[]
    def mock_run(*args,**kw):
        tracked.append(args)
        if args[-1]=="--verify":return ""
        if args[-1]=="--preflight":return json.dumps({"standing":"NATIVE_API_AUTHORIZED_READONLY"})
        if args[1]=="show":
            if args[-2]=="MainPID":return "42"
            return "inactive" if args[2]==bundle.SVC_NAME else "active"
        assert args[1] in ("stop","start","daemon-reload")
        assert args[1]=="daemon-reload" or args[2]==bundle.TIMER_NAME
        return ""
    monkeypatch.setattr(bundle,"run",mock_run)
    def real_gate():
        assert store.token()!=old
        assert unit.read_bytes()==bundle.SOURCE_SVC.read_bytes()
        assert pending.read_bytes()==b"unchanged provider outcome"
        if scenario=="verify_failure":raise ValueError("loaded unit mismatch")
        return {"standing":"NATIVE_BUNDLE_INSTALLED_SOURCE_MATCH"}
    monkeypatch.setattr(bundle,"verify",real_gate)
    if scenario=="success":
        assert bundle.install()["newTimerCreated"] is False
        assert store.token()!=old
        assert (root/"native_generation.py").is_file()
    else:
        with pytest.raises(ValueError):bundle.install()
        assert store.token()==(old if scenario=="verify_failure" else None)
        assert unit.read_bytes()==b"legacy service" and timer.read_bytes()==b"legacy timer"
        assert unit.stat().st_mode & 0o777 == 0o600
        if scenario=="verify_failure":
            assert pointer.read_text()==" "+old+"\n" and pointer.stat().st_mode & 0o777 == 0o600
        assert not (root/"native_generation.py").exists()
    assert pending.read_bytes()==b"unchanged provider outcome"
    commands=[x[1] for x in tracked if x[0]=="/usr/bin/systemctl"]
    if scenario=="legacy_pending":
        assert all(x=="show" for x in commands)
    else:
        assert "stop" in commands and commands[-1] in ("start","show")


@pytest.mark.parametrize("bad", ["admission", "epoch", "unit", "mode", "symlink"])
def test_prepaused_receipt_requires_durable_private_valid_preimages(tmp_path, monkeypatch, bad):
    import base64
    import json
    from types import SimpleNamespace

    import native_bundle as b

    # The fixture is safe on non-root CI: emulate only the receipt owner UID.
    actual_fstat = b.os.fstat

    def owner(fd):
        found = actual_fstat(fd)
        return SimpleNamespace(st_uid=0, st_mode=found.st_mode)

    real_os = b.os

    class ReceiptOS:
        def __getattr__(self, name):
            return owner if name == "fstat" else getattr(real_os, name)

    monkeypatch.setattr(b, "os", ReceiptOS())
    receipt = {
        "version": 1, "bootId": "01234567-89ab-cdef-0123-456789abcdef",
        "fencedAtTicks": 12, "oldProvider": [40, 11, 101], "provider": [41, 13, 102],
        "legacyAdmissionsClosed": True, "lastAttemptSha256": None,
        "legacyUnits": {name: {"bytes": base64.b64encode(("old " + name).encode()).decode(),
                               "mode": 0o600, "uid": 0, "gid": 0}
                        for name in (b.SVC_NAME, b.TIMER_NAME)},
    }
    p = tmp_path / "first-cut.json"
    p.write_text(json.dumps(receipt))
    p.chmod(0o600)
    parsed = b.load_prepaused_receipt(p)
    assert parsed["legacyUnits"][b.SVC_NAME] == (("old " + b.SVC_NAME).encode(), 0o600, 0, 0)
    if bad == "admission":
        receipt["legacyAdmissionsClosed"] = False
    elif bad == "epoch":
        receipt["provider"][1] = receipt["fencedAtTicks"]
    elif bad == "unit":
        receipt["legacyUnits"][b.SVC_NAME]["bytes"] = "not-base64!"
    elif bad == "mode":
        p.chmod(0o644)
    elif bad == "symlink":
        original = p
        p = tmp_path / "authority-link"
        p.symlink_to(original)
    if bad in ("admission", "epoch", "unit"):
        p.write_text(json.dumps(receipt))
    with pytest.raises((ValueError, OSError)):
        b.load_prepaused_receipt(p)


def test_prepaused_stage_verifies_bundle_without_admitting_shared_launcher(tmp_path, monkeypatch):
    import json

    import native_generation as generation

    root = tmp_path / "releases"
    store = generation.GenerationStore(root, tmp_path / "publish.lock")
    unit = tmp_path / "installed.service"
    timer = tmp_path / "installed.timer"
    for p in (unit, timer):
        p.write_bytes(b"old")
    monkeypatch.setattr(bundle, "DEST", root)
    monkeypatch.setattr(bundle, "INSTALLED_SVC", unit)
    monkeypatch.setattr(bundle, "INSTALLED_TIMER", timer)
    monkeypatch.setattr(bundle, "PENDING_PUT", tmp_path / "pending")
    monkeypatch.setattr(bundle, "EFFECT_LOCK", tmp_path / "effects.lock")
    monkeypatch.setattr(bundle, "GenerationStore", lambda _root: store)
    monkeypatch.setattr(bundle.os, "geteuid", lambda: 0)
    monkeypatch.setattr(bundle, "require_prepaused", lambda *args, **kw: None)

    def commands(*argv, **kw):
        if argv[-2:] == ("MainPID", "--value"):
            return "42"
        if argv[-1] == "--preflight":
            return json.dumps({"standing": "NATIVE_API_AUTHORIZED_READONLY"})
        if argv[-2:] == ("ActiveState", "--value"):
            return "inactive"
        assert "start" not in argv and "stop" not in argv
        return ""

    monkeypatch.setattr(bundle, "run", commands)

    def verify_stage(*, staged_generation):
        assert store.verify_generation(staged_generation).is_dir()
        assert store.token() is None
        return {"standing": "NATIVE_BUNDLE_INSTALLED_SOURCE_MATCH"}

    monkeypatch.setattr(bundle, "verify", verify_stage)
    receipt = bundle.install(prepaused={})
    assert receipt["timerResumed"] is False and receipt["writerAdmitted"] is False
    monkeypatch.setattr(generation, "GenerationStore", lambda: store)
    monkeypatch.setattr(generation.sys, "argv", ["native_generation.py", "--recover"])
    calls = []
    monkeypatch.setattr(generation.os, "execve", lambda *args: calls.append(args))
    assert generation.main() == 1
    assert not calls
    store.activate(receipt["generation"])
    assert generation.main() == 0
    assert len(calls) == 1
