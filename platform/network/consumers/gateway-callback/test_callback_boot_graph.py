import json,os,sys,subprocess,tempfile,socket
from pathlib import Path
root=Path(__file__).resolve().parent
with tempfile.TemporaryDirectory(prefix='callback-boot-graph-') as temp:
    t=Path(temp)
    marker = t / "explicit-opt-in"
    marker.touch()
    connect = t / "connect.sock"
    with socket.socket(socket.AF_UNIX) as preissued:
        preissued.bind(str(connect))
    for n in ('network-v2-gateway-callback-dns.socket','network-v2-gateway-callback-transport.socket'):
        unit = (root/n).read_text()
        # Keep the input dependency graph exact, but no host-state conditions.
        # A private pre-issued Unix endpoint makes the native resolver gate true.
        unit = "\n".join(
            f"ConditionPathIsSocket={connect}" if line.startswith("ConditionPathIsSocket=")
            else f"ConditionPathIsDirectory={t}" if line.startswith("ConditionPathIsDirectory=")
            else line
            for line in unit.splitlines()
        ) + "\n"
        (t/n).write_text(unit)
    for n in ('network-v2-gateway-callback-dns@.service','network-v2-gateway-callback-transport.service'):
        (t/n).write_text('[Service]\nExecStart=/usr/bin/true\n')
    (t/'ordivon-gateway.service').write_text('[Service]\nExecStart=/usr/bin/true\n')
    (t/'network-v2-shared-egress.target').write_text('[Unit]\nDescription=private fixture alias\n')
    for n in ('network-v2-gluetun-owned.service','network-v2-gluetun-owned-adapter.service'):
        (t/n).write_text('[Unit]\nAfter=basic.target\n[Service]\nExecStart=/usr/bin/true\n')
    for service,f in [('ordivon-gateway.service','cold-gateway.candidate.conf'),
                      ('network-v2-gateway-callback-dns.socket','cold-resolver.candidate.conf'),
                      ('network-v2-gateway-callback-transport.socket','cold-transport.candidate.conf')]:
        x=t/f'{service}.d';x.mkdir()
        s=(root/f).read_text()
        s = "\n".join(
            f"ConditionPathExists={marker}" if line.startswith("ConditionPathExists=") else line
            for line in s.splitlines()
        ) + "\n"
        if sys.argv[1] == 'default-socket-dependencies' and service.endswith('.socket'):
            s=s.replace('DefaultDependencies=no\n','')
        (x/'94-fixture.conf').write_text(s)
    start=t/'callback-fixture-boot.target';start.write_text('[Unit]\nRequires=basic.target network-v2-shared-egress.target network-v2-gluetun-owned.service network-v2-gluetun-owned-adapter.service ordivon-gateway.service\nAfter=basic.target network-v2-gluetun-owned.service network-v2-gluetun-owned-adapter.service ordivon-gateway.service\n')
    env=os.environ|{'SYSTEMD_UNIT_PATH':str(t)+':'}
    op=subprocess.run(('/usr/bin/systemd-analyze','verify','--recursive-errors=yes',str(start)),capture_output=True,text=True,env=env,timeout=12)
    cycle = 'Found ordering cycle' in op.stderr
    if sys.argv[1] == 'default-socket-dependencies':
        if not cycle:
            raise RuntimeError(f'native cold ordering negative failed rc={op.returncode}: {op.stderr}')
    elif op.returncode or cycle:
        raise RuntimeError(op.stderr)
    print(json.dumps({"case": sys.argv[1], "cycle": cycle, "nativeRc": op.returncode}))
