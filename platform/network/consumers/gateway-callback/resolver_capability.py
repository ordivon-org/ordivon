#!/usr/bin/env python3
"""One fixed provider DNS answer per authenticated native Gateway stream."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import select
import socket
import stat
import struct
import subprocess
import time
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

HOST = "connectors.api.openai.com"
ROOT = Path("/run/private/ordivon-network-v2-gateway-callback")
MOUNT = Path("/run/ordivon-gateway-callback")
GENERATION_FILE = "generation.json"
OWNER = "network-v2-gluetun-owned.service"
ADAPTER = "network-v2-gluetun-owned-adapter.service"
ALIAS = "network-v2-shared-egress.target"
ALIAS_NAME = "network-v2-browserless.target"
UPSTREAM_NET = Path("/run/netns/nv2-browserless-prod")
GATEWAY = "ordivon-gateway.service"
ENV = {"PATH": "/usr/bin", "LC_ALL": "C"}


class Refused(Exception):
    pass


@dataclass(frozen=True)
class SocketIdentity:
    device: int
    inode: int


@dataclass(frozen=True)
class LocalPeer:
    pid: int
    uid: int
    gid: int
    cgroup: str


@dataclass(frozen=True)
class OwnerEpoch:
    generation: str
    transport: SocketIdentity
    resolver: SocketIdentity
    provider_pid: int
    namespace: SocketIdentity | None = None


def require(test: bool, code: str):
    if not test:
        raise Refused(code)


def checked_path(path: Path, sock: bool = False):
    s = path.stat(follow_symlinks=not sock)
    require(not sock or (stat.S_ISSOCK(s.st_mode) and s.st_uid == 0), "UnsafeSocketIdentity")
    return SocketIdentity(s.st_dev, s.st_ino)


def peer_credential(conn: socket.socket):
    fmt = "3i"
    return struct.unpack(fmt, conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize(fmt)))


def ctl(*args, timeout=0.75, pass_fds=()):
    try:
        op = subprocess.run(args, capture_output=True, text=True, env=ENV, timeout=timeout, pass_fds=pass_fds)
    except (OSError, subprocess.TimeoutExpired):
        raise Refused("NativeAuthorityUnavailable") from None
    require(op.returncode == 0 and len(op.stdout) <= 16384, "NativeAuthorityUnavailable")
    return op.stdout


def systemd(unit):
    keys = ("Id", "Names", "ActiveState", "LoadState", "NeedDaemonReload", "InvocationID", "FragmentPath")
    if unit.endswith(".service"):
        keys += ("MainPID", "ControlGroup", "NetworkNamespacePath")
    lines = ctl("/usr/bin/systemctl", "show", unit, *(f"--property={k}" for k in keys)).splitlines()
    observed = dict(line.split("=", 1) for line in lines if "=" in line)
    require(set(observed) == set(keys), "NativeUnitsIncomplete")
    return observed


def stable(record):
    return (record["ActiveState"] == "active" and record["LoadState"] == "loaded"
            and record["NeedDaemonReload"] == "no"
            and re.fullmatch(r"[a-f0-9]{32}", record["InvocationID"]) is not None)


def gateway_identity() -> LocalPeer:
    facts = systemd(GATEWAY)
    require(stable(facts) and facts["Id"] == GATEWAY, "GatewayUnavailable")
    pid = int(facts["MainPID"])
    require(pid > 1, "GatewayUnavailable")
    info = Path(f"/proc/{pid}/status").read_text()
    values = tuple(int(re.search(fr"^{field}:\s+\d+\s+(\d+)\b", info, re.M)[1])
                   for field in ("Uid", "Gid"))
    cg = Path(f"/proc/{pid}/cgroup").read_text().strip()
    expected = facts["ControlGroup"]
    require(values[0] > 0 and values[1] > 0 and expected and cg == f"0::{expected}", "PeerNotGateway")
    return LocalPeer(pid, *values, expected)


def formal_dns_owner(pid: int):
    prefix = ("/usr/bin/nsenter", f"--net=/proc/{pid}/ns/net")
    route = json.loads(ctl(*prefix, "/usr/bin/ip", "-j", "-4", "route", "get", "127.0.0.1"))
    require(len(route) == 1 and route[0].get("dst") == "127.0.0.1" and
            route[0].get("type") == "local" and route[0].get("dev") == "lo" and "gateway" not in route[0],
            "FormalDnsLoopbackUnavailable")
    for proto in ("-lunpe", "-ltnpe"):
        v4 = ctl(*prefix, "/usr/bin/ss", "-H", "-4", proto, "sport = :53").splitlines()
        v6 = ctl(*prefix, "/usr/bin/ss", "-H", "-6", proto, "sport = :53").splitlines()
        require(not v4 and len(v6) == 1 and bool(set(v6[0].split()) & {"*:53", "[::]:53"})
                and re.findall(r"pid=(\d+)", v6[0]) == [str(pid)]
                and re.findall(r"(?:^|\s)v6only:([01])(?:\s|$)", v6[0]) == ["0"],
                "FormalDnsListenerUnbound")


def container_authority(owner):
    require(owner["FragmentPath"] == f"/run/systemd/generator/{OWNER}" and
            owner["ControlGroup"] == f"/system.slice/{OWNER}", "ProviderUnitUnbound")
    root = Path("/sys/fs/cgroup") / owner["ControlGroup"].lstrip("/")
    rp = root.stat(follow_symlinks=False)
    require(stat.S_ISDIR(rp.st_mode) and rp.st_uid == 0, "ProviderContainerUnbound")
    entries = [p for p in root.iterdir() if re.fullmatch(r"libpod-payload-[a-f0-9]{64}", p.name)]
    require(len(entries) == 1, "ProviderContainerUnbound")
    scope = entries[0].stat(follow_symlinks=False)
    require(stat.S_ISDIR(scope.st_mode) and scope.st_uid == 0, "ProviderContainerUnbound")
    monitor = int(owner["MainPID"])
    require(monitor > 1 and os.readlink(f"/proc/{monitor}/exe") == "/usr/bin/conmon" and
            (root/"runtime/cgroup.procs").read_text().split() == [str(monitor)], "ProviderMonitorUnbound")
    ps = (entries[0]/"cgroup.procs").read_text().split()
    require(len(ps) == 1 and ps[0].isdigit(), "ProviderContainerUnbound")
    cp = int(ps[0]); process = Path(f"/proc/{cp}")
    require(cp > 1 and (process/"cgroup").read_text().strip() ==
            f"0::{owner['ControlGroup']}/{entries[0].name}", "ProviderContainerUnbound")
    nspid = re.search(r"^NSpid:[\t ]+(\d+)[\t ]+(\d+)$", (process/"status").read_text(), re.M)
    require(bool(nspid) and (int(nspid[1]), int(nspid[2])) == (cp,1) and
            checked_path(process/"ns/pid") != checked_path(Path("/proc/self/ns/pid")) and
            Path(os.readlink(process/"exe")).name == "gluetun-entrypoint", "ProviderContainerUnbound")
    fragment = Path(owner["FragmentPath"])
    meta = fragment.stat(follow_symlinks=False)
    require(stat.S_ISREG(meta.st_mode) and meta.st_uid == 0 and not meta.st_mode & 0o022,
            "ProviderUnitUnbound")
    # Local cgroup ID and loaded owner unit content only influence the opaque epoch.
    return cp, (entries[0].name, scope.st_dev, scope.st_ino, hashlib.sha256(fragment.read_bytes()).hexdigest())


def owned_view():
    # Keep the host's exclusive root private even though only its fixed child
    # is traversable from the Gateway's read-only directory mount.
    view = ROOT / "view"
    for path, mode in ((ROOT, 0o700), (view, 0o711)):
        info = path.stat(follow_symlinks=False)
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0
                and stat.S_IMODE(info.st_mode) == mode, "UnsafeSocketIdentity")
    return view


def owner_sockets(*, publishing: bool = False) -> tuple[SocketIdentity, SocketIdentity]:
    view = owned_view()
    names = ("connect.sock", "resolve.sock")
    expected = frozenset(names if publishing else (*names, GENERATION_FILE))
    fd = os.open(view, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        held = os.fstat(fd)
        require(held.st_uid == 0 and stat.S_IMODE(held.st_mode) == 0o711,
                "UnsafeSocketIdentity")
        require(frozenset(os.listdir(fd)) == expected, "CallbackViewUnavailable")
        identities = []
        for name in names:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            require(info.st_uid == 0 and stat.S_ISSOCK(info.st_mode), "UnsafeSocketIdentity")
            identities.append(SocketIdentity(info.st_dev, info.st_ino))
        # Detect a changed observation without asserting that trusted root is immutable.
        current = owned_view().stat(follow_symlinks=False)
        require((held.st_dev, held.st_ino) == (current.st_dev, current.st_ino)
                and frozenset(os.listdir(fd)) == expected, "CallbackViewUnavailable")
        return identities[0], identities[1]
    finally:
        os.close(fd)


def standing(peer: LocalPeer) -> OwnerEpoch:
    require(gateway_identity() == peer, "PeerNotGateway")
    tr, dns = owner_sockets()
    mounted = Path(f"/proc/{peer.pid}/root") / MOUNT.relative_to("/")
    require(tr == checked_path(mounted / "connect.sock", True)
            and dns == checked_path(mounted / "resolve.sock", True), "GatewayMountUnbound")
    require(checked_path(Path(f"/proc/{peer.pid}/ns/time")) == checked_path(Path("/proc/self/ns/time")),
            "GatewayClockUnbound")
    require(checked_path(Path(f"/proc/{peer.pid}/ns/net")) == checked_path(Path("/proc/1/ns/net")),
            "GatewayNetworkNamespaceUnbound")
    source = owned_view().stat(follow_symlinks=False)
    actual = mounted.stat(follow_symlinks=False)
    require(stat.S_ISDIR(actual.st_mode) and (actual.st_dev, actual.st_ino)
            == (source.st_dev, source.st_ino)
            and bool(os.statvfs(mounted).f_flag & os.ST_RDONLY), "GatewayMountUnbound")
    stamp_identity, stamp = load_generation(owned_view() / GENERATION_FILE)
    require(stamp_identity == load_generation(mounted / GENERATION_FILE)[0], "GatewayMountUnbound")
    return verified_epoch(owner_epoch(tr,dns), stamp)


def owner_epoch(tr,dns):
    owner, adapter, alias = (systemd(unit) for unit in (OWNER, ADAPTER, ALIAS))
    require(all(stable(x) for x in (owner, adapter, alias))
            and owner["Id"] == OWNER and adapter["Id"] == ADAPTER
            and alias["Id"] == ALIAS_NAME and ALIAS in alias["Names"].split(),
            "ProviderSelectionUnavailable")
    require(all(systemd(unit)["ActiveState"] == "inactive" for unit in (
        "network-v2-browserless-wireguard.service", "network-v2-browserless-provider-carrier.service")),
        "ProviderSelectionUnavailable")
    ap = int(adapter["MainPID"])
    require(ap > 1 and adapter["NetworkNamespacePath"] == str(UPSTREAM_NET)
            and checked_path(Path(f"/proc/{ap}/ns/net")) == checked_path(UPSTREAM_NET),
            "AdapterNamespaceUnbound")
    cp, container = container_authority(owner)
    ns = checked_path(Path(f"/proc/{cp}/ns/net"))
    require(ns != checked_path(UPSTREAM_NET) and ns != checked_path(Path("/proc/1/ns/net")),
            "ProviderContainerUnbound")
    formal_dns_owner(cp)
    epoch = (owner["InvocationID"], adapter["InvocationID"], alias["InvocationID"],
             container, cp, asdict(ns), asdict(tr), asdict(dns))
    return OwnerEpoch(hashlib.sha256(json.dumps(epoch, sort_keys=True).encode()).hexdigest(), tr, dns, cp, ns)


def payload(epoch):
    return {"v": 1, "host": HOST, "generation": epoch.generation,
            "transport": asdict(epoch.transport), "resolver": asdict(epoch.resolver)}


def load_generation(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW), "rb") as f:
        s = os.fstat(f.fileno())
        require(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and
                stat.S_IMODE(s.st_mode) == 0o444 and s.st_size <= 512, "OwnerStampUnbound")
        wire = f.read(513)
    data = json.loads(wire)
    require(wire.endswith(bytes([10])) and wire.count(bytes([10])) == 1 and len(wire) <= 512
            and type(data) is dict and set(data) == {"v","host","generation","transport","resolver"}
            and type(data["v"]) is int and data["v"] == 1 and data["host"] == HOST
            and type(data["generation"]) is str and re.fullmatch(r"[a-f0-9]{64}", data["generation"]),
            "OwnerStampUnbound")
    for key in ("transport","resolver"):
        r = data[key]
        require(type(r) is dict and set(r) == {"device","inode"} and type(r["device"]) is int
                and r["device"] >= 0 and type(r["inode"]) is int and r["inode"] > 0, "OwnerStampUnbound")
    require(wire == json.dumps(data, sort_keys=True, separators=(",",":")).encode() + bytes([10]),
            "OwnerStampUnbound")
    return SocketIdentity(s.st_dev,s.st_ino), data


def verified_epoch(current, stamped):
    require(payload(current) == stamped, "OwnerGenerationChanged")
    return current


def commission(path, epoch, *, staging=None):
    # No replace or refresh. Stopping both owned sockets and CAS retiring the
    # old inode is required before a different native pairing can be admitted.
    wire = json.dumps(payload(epoch), sort_keys=True,separators=(",",":")).encode() + bytes([10])
    # Stage outside the consumer view. Publish only its canonical filename.
    with tempfile.NamedTemporaryFile(dir=staging or path.parent) as ready:
        os.fchmod(ready.fileno(), 0o444)
        ready.write(wire)
        ready.flush()
        os.fsync(ready.fileno())
        os.link(ready.name, path, follow_symlinks=False)
    parent = os.open(path.parent,os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    verified_epoch(epoch, load_generation(path)[1])


def query(standing: OwnerEpoch):
    native = "/usr/local/libexec/network-v2/gateway-callback-native-dns.py"
    fd = os.open(f"/proc/{standing.provider_pid}/ns/net", os.O_RDONLY | os.O_CLOEXEC)
    try:
        ns = os.fstat(fd)
        require(SocketIdentity(ns.st_dev, ns.st_ino) == standing.namespace, "ProviderGenerationChanged")
        line = ctl("/usr/bin/nsenter", f"--net=/proc/self/fd/{fd}",
                   "/usr/bin/python3", "-IB", native, "formal_private_pipe", timeout=2.7, pass_fds=(fd,))
    finally:
        os.close(fd)
    result = json.loads(line)
    require(type(result) is dict and set(result) ==
            {"native","v4","v6","v4CnameDepth","v6CnameDepth","minimumTtl"}
            and result["native"] == "c-ares-1.34.9"
            and all(type(result[k]) is int and 0 <= result[k] <= 8 for k in ("v4CnameDepth","v6CnameDepth")),
            "ProviderDnsInvalid")
    return result["v4"], result["v6"], result["minimumTtl"]


def public(value, family):
    require(type(value) is str and len(value) <= 39, "ProviderDnsInvalid")
    try:
        a = family(value)
    except ValueError:
        raise Refused("ProviderDnsInvalid") from None
    require(value == str(a) and a.is_global and not (a.is_multicast or a.is_reserved or
            a.is_private or a.is_loopback or a.is_link_local or a.is_unspecified) and not
            (isinstance(a,ipaddress.IPv6Address) and (a.ipv4_mapped or a.sixtofour or a.teredo)),
            "ProviderDnsInvalid")
    return value


def issue(conn, observe, lookup, peer, *, clock=time.monotonic_ns):
    require(peer_credential(conn) == (peer.pid, peer.uid, peer.gid), "PeerNotGateway")
    require(not _pending(conn), "UnexpectedQueryBytes")
    before = observe(peer)
    started = clock()
    a, aaaa, ttl = lookup(before)
    require(type(ttl) is int and 0 < ttl <= 0xFFFFFFFF, "ProviderDnsExpired")
    expires = started + min(ttl, 5) * 1_000_000_000
    for seq, family in ((a, ipaddress.IPv4Address), (aaaa, ipaddress.IPv6Address)):
        require(type(seq) is list and 0 < len(seq) <= 48, "ProviderDnsInvalid")
        for value in seq:
            public(value, family)
        require(len(set(seq)) == len(seq), "ProviderDnsInvalid")
    require(not _pending(conn), "UnexpectedQueryBytes")
    require(before == observe(peer), "OwnerGenerationChanged")
    require(clock() < expires, "ProviderDnsExpired")
    return json.dumps({"v":1, "host":HOST, "family":"ipv4-only", "generation":before.generation,
                       "transport":asdict(before.transport), "ipv4":a, "ipv6":aaaa, "validThroughMonotonicNs":expires},
                      separators=(",",":")).encode() + b"\n"


def _pending(conn) -> bool:
    if not select.select([conn], [], [], 0)[0]:
        return False
    try:
        return bool(conn.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT))
    except BlockingIOError:
        return False


def observe_adapter():
    adapter, owner, alias = (systemd(unit) for unit in (ADAPTER, OWNER, ALIAS))
    require(all(stable(x) for x in (owner, adapter, alias)) and adapter["Id"] == ADAPTER
            and owner["Id"] == OWNER and alias["Id"] == ALIAS_NAME and ALIAS in alias["Names"].split(),
            "ProviderSelectionUnavailable")
    ap = int(adapter["MainPID"])
    require(ap > 1 and adapter["NetworkNamespacePath"] == str(UPSTREAM_NET)
            and checked_path(Path(f"/proc/{ap}/ns/net")) == checked_path(UPSTREAM_NET)
            and os.readlink(f"/proc/{ap}/exe") == "/usr/bin/sing-box", "AdapterNamespaceUnbound")
    for fam in ("-4", "-6"):
        require(json.loads(ctl("/usr/bin/ip", "-j", "-n", UPSTREAM_NET.name, fam, "route", "show", "default")) == [],
                "ProviderRouteOwnerUnbound")
    bound = ctl("/usr/bin/nsenter", f"--net={UPSTREAM_NET}", "/usr/bin/ss", "-H", "-ltnp",
                "sport = :19680").splitlines()
    require(len(bound) == 1 and "10.252.246.2:19680" in bound[0].split()
            and re.findall(r"pid=([0-9]+)", bound[0]) == [str(ap)], "ProviderRouteOwnerUnbound")
    require(adapter == systemd(ADAPTER) and owner == systemd(OWNER) and alias == systemd(ALIAS),
            "ProviderGenerationChanged")


def main():
    try:
        if __import__("sys").argv[1:] in (["authorize-transport"], ["commission"]):
            require(os.geteuid() == 0, "OwnerAuthorityUnavailable")
            observe_adapter()
            publishing = __import__("sys").argv[1] == "commission"
            epoch = owner_epoch(*owner_sockets(publishing=publishing))
            path = owned_view() / GENERATION_FILE
            # One native evidence scope; owner generation may not drift during issuance.
            require(epoch == owner_epoch(*owner_sockets(publishing=publishing)),
                    "OwnerGenerationChanged")
            if publishing:
                commission(path, epoch, staging=ROOT)
                # READY requires the exact three-entry view after publication.
                require(epoch == owner_epoch(*owner_sockets()), "OwnerGenerationChanged")
            verified_epoch(epoch, load_generation(path)[1])
            return 0
        if __import__("sys").argv[1:] == ["observe-adapter"]:
            observe_adapter()
            return 0
        require(len(__import__("sys").argv) == 1, "NativeAuthorityUnavailable")
        with socket.socket(fileno=os.dup(0)) as conn:
            conn.settimeout(0.5)
            peer = gateway_identity()
            conn.sendall(issue(conn, standing, query, peer))
        return 0
    except (Refused, OSError, ValueError, TypeError, KeyError, IndexError) as err:
        # No exception message, endpoint, raw owner/process data or answer goes to journald.
        print("callback_dns=not_issued", file=__import__("sys").stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
