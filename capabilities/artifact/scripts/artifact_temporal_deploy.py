#!/usr/bin/env python3
"""Plan/apply the Artifact Temporal worker on the existing Temporal server."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
MAIN=Path('/root/projects/ordivon/capabilities/artifact')
REPO=MAIN.parents[1]
SUBTREE='capabilities/artifact'
RELEASES=Path('/opt/ordivon/artifact/releases')
UNIT='ordivon-artifact-temporal-worker.service'
SOURCE_UNIT=ROOT/'systemd'/UNIT
SYSTEM_UNIT=Path('/etc/systemd/system')/UNIT
TEMPORAL_PY=Path('/root/.local/share/ordivon-workstation/artifact-python-v1/current/bin/python')
STATE=Path('/root/.local/state/ordivon-workstation/artifact-temporal')
SERVER_UNIT='temporal.service'
def sha(p:Path)->str:return hashlib.sha256(p.read_bytes()).hexdigest()
def active(unit:str)->bool:return subprocess.run(['/usr/bin/systemctl','is-active','--quiet',unit],check=False).returncode==0
def temporal_sdk_version()->str|None:
    if not TEMPORAL_PY.is_file():return None
    p=subprocess.run([str(TEMPORAL_PY),'-c','from importlib.metadata import version;print(version("temporalio"))'],text=True,capture_output=True,check=False,timeout=15)
    return p.stdout.strip() if p.returncode==0 else None
def ensure_no_running_artifact_workflows(root: Path|None=None)->None:
    root=ROOT if root is None else root
    # Consume the canonical workflow type from the Worker module itself:
    # a hand-typed visibility name can silently return zero false matches.
    # Run through the pinned, already-installed Artifact carrier SDK; this
    # stdlib deployment CLI does not need its own Temporal environment.
    code = """
import asyncio
import sys
sys.path.insert(0,sys.argv[1])
sys.path.insert(0,sys.argv[4])
from artifact_temporal_workflow import ARTIFACT_WORKFLOW
from temporalio.client import Client

async def main():
    client=await Client.connect(sys.argv[2], namespace=sys.argv[3])
    query=f'ExecutionStatus="Running" AND WorkflowType="{ARTIFACT_WORKFLOW}"'
    async for _ in client.list_workflows(query=query, page_size=1):
        print("1")
        return
    print("0")

asyncio.run(main())
"""
    observed = subprocess.run(
        [str(TEMPORAL_PY), '-c', code, str(root/'scripts'),
         '127.0.0.1:17233', 'default', str(root)],
        capture_output=True, text=True, check=False, timeout=25,
        env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'},
    )
    if observed.returncode or observed.stdout.strip() not in ('0','1'):
        raise RuntimeError('Artifact Temporal workflow visibility unavailable; refusing restart')
    if observed.stdout.strip() == '1':
        raise RuntimeError('running Artifact workflows block Worker restart')


def git(*args: str)->bytes:
    return subprocess.check_output(['git','-C',str(REPO),*args],timeout=30)


def protected_revision(revision: str)->bool:
    if not re.fullmatch(r'[0-9a-f]{40}',revision):
        return False
    # The existing canonical Git remote is the source authority, not checkout HEAD.
    remote=git('ls-remote','origin','refs/heads/main').decode().splitlines()
    if len(remote)!=1 or len(remote[0].split())!=2 or remote[0].split()[1]!='refs/heads/main':
        return False
    tip=remote[0].split()[0]
    if not re.fullmatch(r'[0-9a-f]{40}',tip):
        return False
    # An unrelated main advance must not invalidate the same reviewed Artifact tree.
    if subprocess.run(['git','-C',str(REPO),'merge-base','--is-ancestor',revision,tip],check=False,timeout=30).returncode:
        return False
    if git('rev-parse',f'{revision}:{SUBTREE}')!=git('rev-parse',f'{tip}:{SUBTREE}'):
        return False
    return git('show',f'{revision}:{SUBTREE}/scripts/artifact_temporal_deploy.py')==Path(__file__).read_bytes()


def verify_source(root: Path, revision: str)->None:
    expected={}
    for item in git('ls-tree','-rz',revision,'--',SUBTREE).split(b'\0'):
        if not item:continue
        meta,name=item.split(b'\t',1)
        mode,kind,oid=meta.split()
        if kind!=b'blob' or mode not in (b'100644',b'100755'):
            raise ValueError('unsupported release Git entry')
        expected[os.fsdecode(name)[len(SUBTREE)+1:]]=(mode,oid)
    if not expected or not root.is_dir() or root.is_symlink():
        raise ValueError('missing release source')
    directories={parent for name in expected for parent in Path(name).parents}
    if root.stat().st_mode&0o222:
        raise ValueError('writable release root')
    seen=set()
    regular=[]
    for directory,dirs,files in os.walk(root,followlinks=False):
        for name in dirs:
            path=Path(directory)/name
            if path.is_symlink() or path.relative_to(root) not in directories or path.stat().st_mode&0o222:
                raise ValueError(f'unexpected or writable release directory {path}')
        for name in files:
            path=Path(directory)/name
            relative=str(path.relative_to(root))
            mode=path.lstat().st_mode
            if relative not in expected or not stat.S_ISREG(mode) or mode&0o222:
                raise ValueError(f'unexpected or writable release entry {relative}')
            git_mode,oid=expected[relative]
            if bool(mode&0o111)!=(git_mode==b'100755'):
                raise ValueError(f'release executable bit differs {relative}')
            regular.append((path,oid))
            seen.add(relative)
    if seen!=set(expected):
        raise ValueError('missing release entries')
    for start in range(0,len(regular),64):
        batch=regular[start:start+64]
        hashes=git('hash-object','--no-filters','--',*(str(path) for path,_ in batch)).splitlines()
        if len(hashes)!=len(batch):
            raise ValueError('release blob observation count differs')
        for (path,oid),actual in zip(batch,hashes,strict=True):
            if actual!=oid:
                raise ValueError(f'release source differs {path.relative_to(root)}')


def materialize(revision: str)->Path:
    if not re.fullmatch(r'[0-9a-f]{40}',revision):
        raise ValueError('full Git revision required')
    RELEASES.mkdir(parents=True,exist_ok=True)
    destination=RELEASES/revision
    root=destination/SUBTREE
    if destination.is_symlink() or RELEASES.is_symlink():
        raise ValueError('release location is a symlink')
    if not destination.exists():
        # Native Git archive supplies the reviewed bytes; verify before publishing.
        with tempfile.TemporaryDirectory(prefix='.stage-',dir=RELEASES) as scratch:
            stage=Path(scratch)/'source'
            stage.mkdir()
            archive=Path(scratch)/'source.tar'
            with archive.open('wb') as stream:
                subprocess.run(['git','-C',str(REPO),'archive',revision,SUBTREE],stdout=stream,check=True,timeout=60)
            with tarfile.open(archive) as source:
                source.extractall(stage,filter='data')
            for directory,dirs,files in os.walk(stage,topdown=False):
                for name in files:
                    path=Path(directory)/name
                    if not path.is_file() or path.is_symlink():
                        raise ValueError('unsupported release archive entry')
                    path.chmod(0o555 if path.stat().st_mode&0o111 else 0o444)
                # Moving a directory across parents updates its '..' entry.
                # Keep only the private staging wrapper writable until rename;
                # the exact Artifact subtree is already sealed and verified.
                if Path(directory)!=stage:
                    Path(directory).chmod(0o555)
            verify_source(stage/SUBTREE,revision)
            os.rename(stage,destination)
            destination.chmod(0o555)
    verify_materialized_source(root,revision)
    return root


def verify_materialized_source(root: Path,revision: str)->None:
    destination=RELEASES/revision
    if root!=destination/SUBTREE or RELEASES.is_symlink() or destination.is_symlink() or root.parent.is_symlink():
        raise ValueError('release source location differs or is a symlink')
    if destination.stat().st_mode&0o222 or root.parent.stat().st_mode&0o222:
        raise ValueError('writable release ancestor')
    verify_source(root,revision)


def environment_source_authority(root: Path)->bool:
    # No service or installed runtime is needed to qualify the source.
    # Only the existing protected Git source and sealed release carrier qualify.
    revision=root.parent.parent.name
    if not re.fullmatch(r'[0-9a-f]{40}',revision) or root!=RELEASES/revision/SUBTREE:
        return False
    try:
        if not protected_revision(revision):
            return False
        verify_materialized_source(root,revision)
    except (OSError,ValueError,subprocess.SubprocessError):
        return False
    return True


def prepare_source(revision: str|None)->dict:
    if revision is None or not protected_revision(revision):
        raise RuntimeError('Artifact release source is not the protected source cut')
    root=materialize(revision)
    return {'schemaVersion':1,'kind':'artifact-immutable-source-preparation','sourceRevision':revision,'sourceRoot':str(root)}



def unit_bytes(root: Path)->bytes:
    source=(root/'systemd'/UNIT).read_bytes()
    old=str(MAIN).encode()
    if source.count(old)!=2:
        raise ValueError('unexpected source Unit path contract')
    return source.replace(old,str(root).encode()).replace(b'[Service]\n',b'[Service]\nEnvironment=PYTHONDONTWRITEBYTECODE=1\n',1)


def atomic_unit(content: bytes)->None:
    fd,name=tempfile.mkstemp(prefix='.artifact-worker-',dir=SYSTEM_UNIT.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            os.fchmod(stream.fileno(),0o644)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name,SYSTEM_UNIT)
        fd=os.open(SYSTEM_UNIT.parent,os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    finally:
        if os.path.exists(name):os.unlink(name)


def worker_source_pid(root: Path, *, timeout: float=10.0)->int:
    # Type=simple reports started before the launcher has necessarily entered
    # the qualified source directory and exec'd the actual Worker. Require the
    # same exact source predicates, but observe them within a bounded window.
    deadline=time.monotonic()+timeout
    while True:
        if active(UNIT):
            pid=int(subprocess.check_output(['/usr/bin/systemctl','show',UNIT,'-p','MainPID','--value'],text=True,timeout=10))
            if pid>0:
                try:
                    cwd=Path(f'/proc/{pid}/cwd').resolve(strict=True)
                    argv=Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
                except (FileNotFoundError,ProcessLookupError):
                    pass
                else:
                    if cwd==root and os.fsencode(root/'scripts/artifact_temporal_worker.py') in argv:
                        return pid
        remaining=deadline-time.monotonic()
        if remaining<=0:
            raise RuntimeError('Artifact worker source process did not qualify before deadline')
        time.sleep(min(0.2,remaining))


def worker_source_health(root: Path)->None:
    pid=worker_source_pid(root)

    code = """
import asyncio, socket, sys
from datetime import timedelta
from temporalio.client import Client
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.enums.v1 import TaskQueueType

async def main():
    client=await Client.connect('127.0.0.1:17233',namespace='default')
    identity=f'{sys.argv[1]}@{socket.gethostname()}'
    for _ in range(8):
        seen=[]
        for kind in (TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW,TaskQueueType.TASK_QUEUE_TYPE_ACTIVITY):
            result=await client.workflow_service.describe_task_queue(
                DescribeTaskQueueRequest(namespace='default',task_queue=TaskQueue(name='ordivon-artifact'),task_queue_type=kind),
                timeout=timedelta(seconds=3))
            seen.append(any(p.identity==identity for p in result.pollers))
        if all(seen):
            return
        await asyncio.sleep(1)
    raise RuntimeError('exact Artifact workflow/activity pollers not observed')

asyncio.run(main())
"""
    subprocess.run([str(TEMPORAL_PY),'-B','-c',code,str(pid)],check=True,timeout=35)
    if not active(UNIT) or int(subprocess.check_output(['/usr/bin/systemctl','show',UNIT,'-p','MainPID','--value'],text=True,timeout=10))!=pid:
        raise RuntimeError('Artifact Worker identity changed during health verification')


def plan(revision: str|None=None)->dict:
    source_ok=SOURCE_UNIT.is_file()
    sdk=temporal_sdk_version()
    qualified=bool(revision and protected_revision(revision))
    lock=git('show',f'{revision}:{SUBTREE}/artifact-delivery/artifact-python-runtime-v1.lock.json') if qualified else (ROOT/'artifact-delivery/artifact-python-runtime-v1.lock.json').read_bytes()
    pinned=json.loads(lock)['pythonPackages']['temporalio']
    server=active(SERVER_UNIT)
    return {'schemaVersion':1,'kind':'artifact-temporal-worker-deployment-plan','sourceRoot':str(ROOT),'mainSourceAuthority':qualified,'sourceRevision':revision,'temporalServerActive':server,'temporalSdkVersion':sdk,'temporalSdkPinned':sdk==pinned,'sourceUnitSha256':sha(SOURCE_UNIT) if source_ok else None,'unitInstalledExact':SYSTEM_UNIT.is_file() and source_ok and SYSTEM_UNIT.read_bytes()==SOURCE_UNIT.read_bytes(),'workerActive':active(UNIT),'stateRoot':str(STATE),'applyEligible':qualified and server and sdk==pinned and source_ok}


def apply(revision: str|None=None)->dict:
    current=plan(revision)
    if not current['applyEligible'] or revision is None:
        raise RuntimeError('Artifact Temporal worker deployment is not eligible from this source/runtime cut')
    root=materialize(revision)
    ensure_no_running_artifact_workflows(root)
    STATE.mkdir(parents=True,exist_ok=True)
    with (STATE/'worker-deploy.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return activate(revision,root,current)


def activate(revision: str,root: Path,current: dict)->dict:
    desired=unit_bytes(root)
    if not SYSTEM_UNIT.is_file() or SYSTEM_UNIT.is_symlink() or not active(UNIT):
        raise RuntimeError('existing active Artifact Worker Unit required for reversible upgrade')
    if stat.S_IMODE(SYSTEM_UNIT.stat().st_mode)!=0o644:
        raise RuntimeError('unexpected installed Unit mode')
    before=SYSTEM_UNIT.read_bytes()
    old_cwd=subprocess.check_output(['/usr/bin/systemctl','show',UNIT,'-p','WorkingDirectory','--value'],text=True,timeout=10).strip()
    # Recheck the exact source and original consumer immediately before mutation.
    verify_source(root,revision)
    if not protected_revision(revision) or SYSTEM_UNIT.read_bytes()!=before:
        raise RuntimeError('deployment source or installed Unit changed')
    ensure_no_running_artifact_workflows(root)
    if before==desired:
        worker_source_health(root)
    else:
        # Preserve the exact rollback bytes outside the ephemeral workspace.
        backup=STATE/'worker-unit-preimages'/hashlib.sha256(before).hexdigest()
        backup.parent.mkdir(parents=True,exist_ok=True)
        if not backup.exists():
            with backup.open('xb') as stream:
                stream.write(before)
                stream.flush()
                os.fsync(stream.fileno())
        if backup.read_bytes()!=before:
            raise RuntimeError('rollback Unit preimage differs')
        try:
            atomic_unit(desired)
            subprocess.run(['/usr/bin/systemctl','daemon-reload'],check=True)
            subprocess.run(['/usr/bin/systemctl','restart',UNIT],check=True)
            worker_source_health(root)
        except Exception:
            atomic_unit(before)
            subprocess.run(['/usr/bin/systemctl','daemon-reload'],check=True)
            subprocess.run(['/usr/bin/systemctl','restart',UNIT],check=True)
            worker_source_health(Path(old_cwd))
            raise
    return {**current,'installedSourceRevision':revision,'installedSourceRoot':str(root),'unitInstalledExact':SYSTEM_UNIT.read_bytes()==desired,'workerActive':active(UNIT)}


def main()->int:
    p=argparse.ArgumentParser()
    p.add_argument('--revision')
    action=p.add_mutually_exclusive_group()
    action.add_argument('--apply',action='store_true')
    action.add_argument('--prepare',action='store_true',help='Materialize protected source without starting or requiring services')
    a=p.parse_args()
    r=prepare_source(a.revision) if a.prepare else apply(a.revision) if a.apply else plan(a.revision)
    print(json.dumps(r,sort_keys=True))
    return 0


if __name__=='__main__':raise SystemExit(main())
