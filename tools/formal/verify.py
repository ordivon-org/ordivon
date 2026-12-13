"""Opt-in native formal tools smoke and negative oracles, not a new verifier."""
from __future__ import annotations

# Before any import that can resolve from an untracked module path, reject
# direct nonisolated invocation. Import-as-module remains available to tests.
if __name__ == "__main__":
    import sys
    if not sys.flags.isolated:
        raise SystemExit("Formal verifier requires Python -I before import resolution")

import ast
import copy
import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[1]
# Exact executable proof inputs and their two existing mise manifests.
# This is a bounded source readset, not a Cargo, plugin or dynamic-tool closure.
TOOL_NAMES = ("lean", "z3", "cvc5", "verus", "dafny", "kani", "quint", "alloy")

def _declared_sources(git, head: str) -> tuple[str, ...]:
    # Use the same immutable cut as the per-file byte qualification. A
    # long-lived imported verifier must never retain an earlier cut's scope.
    rows = json.loads(git("show", head + ":tools/formal/source-files.json"))
    if (not isinstance(rows, list) or not 1 <= len(rows) <= 1000
            or any(not isinstance(p, str) or not re.fullmatch(r"[A-Za-z0-9_./-]+", p)
                   or any(part in {"", ".", ".."} for part in p.split("/")) for p in rows)
            or len(set(rows)) != len(rows)
            or not {"tools/formal/verify.py", "tools/formal/source-files.json"} <= set(rows)):
        raise ValueError("invalid or incomplete Formal source scope")
    return tuple(rows)


def qualified_source_cut() -> dict[str, object]:
    """Bind each used proof file to an exact regular Git blob at current HEAD."""
    # Imported callers bypass main(): do not issue evidence from a Python
    # process whose ELF loader was already externally influenced.
    require_unmodified_elf_loader_environment()
    # The proof witness must be bound to this verifier's declared repository,
    # not a foreign Agent/CI Git namespace, object database or config.
    git_env = {key: value for key, value in os.environ.items()
               if not key.startswith("GIT_")}
    git_env["GIT_GRAFT_FILE"] = os.devnull

    def git(*args: str) -> str:
        return subprocess.check_output(
            # Exact SourceCut must read original Git objects, not a mutable
            # refs/replace overlay that can alias the same commit SHA.
            # Linux-only formal tool group uses the OS-owned Git executable.
            # Ambient PATH must not select a fake commit/object reader.
            # This does NOT attest /usr/bin/git or its transitive libraries.
            ["/usr/bin/git", "--no-replace-objects", "-C", str(REPO), *args],
            text=True, stderr=subprocess.PIPE, env=git_env,
        ).strip()

    object_format = git("rev-parse", "--show-object-format=storage")
    if object_format not in {"sha1", "sha256"}:
        raise ValueError(f"unsupported Git object format: {object_format}")
    object_len = 40 if object_format == "sha1" else 64
    head = git("rev-parse", "--verify", "HEAD^{commit}")
    if len(head) != object_len or re.fullmatch(r"[0-9a-f]+", head) is None:
        raise ValueError("unqualified formal Git SourceCut")
    # Use native Git's multi-path operations for this fixed readset.
    # Every path still needs a regular worktree file and an exact tree blob.
    sources = _declared_sources(git, head)
    for relative in sources:
        path = REPO / relative
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"missing or nonregular formal source: {relative}")
    records = git("ls-tree", "-z", head, "--", *sources).split("\0")
    blobs: dict[str, str] = {}
    for record in records:
        if not record:
            continue
        match = re.fullmatch(r"(100644|100755) blob ([0-9a-f]+)\t(.+)", record)
        if (match is None or len(match.group(2)) != object_len
                or match.group(3) not in sources or match.group(3) in blobs):
            raise ValueError("nonregular or untracked Git formal source in exact readset")
        blobs[match.group(3)] = match.group(2)
    if set(blobs) != set(sources):
        missing = sorted(set(sources) - set(blobs))
        raise ValueError(f"nonregular or untracked Git formal source: {missing}")
    # hash-object emits one object ID per argument in input order.
    # It still hashes actual bytes without filters or index stat shortcuts.
    observed = git("hash-object", "--no-filters", "--", *sources).splitlines()
    if len(observed) != len(sources):
        raise ValueError("Git formal source hash inventory differs from readset")
    for relative, digest in zip(sources, observed, strict=True):
        if digest != blobs[relative]:
            raise ValueError(f"Git formal source differs from SourceCut: {relative}")
    blobs = {relative: blobs[relative] for relative in sources}
    return {"gitHead": head, "gitObjectFormat": object_format, "sourceBlobs": blobs}



def verus_toolchain(package: Path, executable: Path, version: str) -> str:
    """Read the compiler ABI from the same mise-verified Verus release."""
    sidecar = package / "version.json"
    if (not package.is_absolute() or package.is_symlink() or executable != package / "verus"
            or executable.is_symlink() or not executable.is_file() or sidecar.is_symlink()
            or not sidecar.is_file() or sidecar.stat().st_size > 16384):
        raise ValueError("Verus entrypoint and metadata must belong to the selected release")
    record = json.loads(sidecar.read_bytes())["verus"]
    if (record["version"] != version or record["profile"] != "release"
            or record["platform"] != {"os": "linux", "arch": "x86_64"}
            or not re.fullmatch(r"[0-9a-f]{40}", record["commit"])
            or not re.fullmatch(r"[0-9a-f]{7,40}", version.rsplit(".", 1)[-1])
            or not record["commit"].startswith(version.rsplit(".", 1)[-1])):
        raise ValueError("Verus package identity differs from the Formal pin")
    target = record["toolchain"].removesuffix(" (overridden by environment variable RUSTUP_TOOLCHAIN)")
    if not re.fullmatch(r"1\.[0-9]{1,4}\.[0-9]{1,3}-x86_64-unknown-linux-gnu", target):
        raise ValueError("Expected one exact stable Linux Verus toolchain")
    return target


def selected_verus_toolchain() -> str:
    import tomllib

    key = "github:verus-lang/verus"
    version = tomllib.loads((ROOT / "mise.toml").read_text())["tools"][key]["version"]

    def selected(*args):
        return Path(subprocess.check_output(["mise", *args], cwd=ROOT, text=True).strip())

    return verus_toolchain(selected("where", key), selected("which", "verus"), version)


def qualified_tool_binaries() -> dict[str, dict[str, str]]:
    """Resolve upstream tools through mise and bind exact executed entrypoint bytes."""
    require_unmodified_elf_loader_environment()
    result: dict[str, dict[str, str]] = {}
    for name in TOOL_NAMES:
        raw_path = subprocess.check_output(
            ["mise", "which", name], cwd=ROOT, text=True, stderr=subprocess.PIPE
        ).strip()
        version = subprocess.check_output(
            ["mise", "which", "--version", name], cwd=ROOT,
            text=True, stderr=subprocess.PIPE
        ).strip()
        path = Path(raw_path).resolve(strict=True)
        if not path.is_file() or not stat.S_ISREG(path.stat().st_mode):
            raise ValueError(f"not a regular verifier executable: {name}")
        if not os.access(path, os.X_OK) or not version:
            raise ValueError(f"verifier executable is unqualified: {name}")
        with path.open("rb") as handle:
            checksum = hashlib.file_digest(handle, "sha256").hexdigest()
        result[name] = {"path": str(path), "version": version, "sha256": checksum}
    # Lean ships its own post-elaboration kernel checker. Reuse the binary
    # from the SAME qualified Lean toolchain, not an unrelated PATH shim.
    # This is not the independent external comparator.
    checker_path = Path(result["lean"]["path"]).with_name("leanchecker")
    if (not checker_path.is_file() or checker_path.is_symlink()
            or not stat.S_ISREG(checker_path.stat().st_mode)
            or not os.access(checker_path, os.X_OK)):
        raise ValueError("Lean toolchain has no qualified leanchecker")
    with checker_path.open("rb") as handle:
        checker_sha = hashlib.file_digest(handle, "sha256").hexdigest()
    result["leanchecker"] = {
        "path": str(checker_path),
        "version": result["lean"]["version"],
        "sha256": checker_sha,
    }
    return result


def qualified_alloy_runtime_resources(alloy_executable: str) -> dict[str, dict[str, str]]:
    """Bind two observed Alloy/JVM code inputs outside the executable ELF.

    These are actual consumed files, not a complete Java/native loader readset.
    """
    root = Path(alloy_executable).parent.parent
    relative_paths = {
        "alloyAppJar": "lib/app/org.alloytools.alloy.dist.jar",
        "alloyJvm": "lib/runtime/lib/server/libjvm.so",
    }
    resources: dict[str, dict[str, str]] = {}
    for name, relative in relative_paths.items():
        path = root / relative
        if (path.is_symlink() or not path.is_file()
                or not stat.S_ISREG(path.stat().st_mode)):
            raise ValueError(f"unqualified Alloy runtime dependency: {name}")
        with path.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        resources[name] = {"path": str(path), "sha256": digest}
    return resources

def observed_z3_elf_dependencies(executable: Path) -> dict[str, object]:
    """Observe glibc's resolved ELF DT_NEEDED closure for ONE native Z3 consumer.

    This is a platform-bounded pre/post input witness, not a complete
    dependency closure: dlopen, child processes, prior loader effects and
    time-of-check/time-of-use remain UNKNOWN. No ldd or executing the target.
    """
    require_unmodified_elf_loader_environment()
    target = executable.resolve(strict=True)
    if not target.is_file():
        raise ValueError("Z3 ELF entrypoint is not a regular file")

    # PT_INTERP is an ELF64 little-endian header reference. Reject other
    # architectures rather than guessing the consumer's dynamic linker.
    import struct
    with target.open("rb") as handle:
        header = handle.read(64)
        if len(header) != 64 or header[:6] != b"\x7fELF\x02\x01":
            raise ValueError("unsupported Z3 ELF format (expected ELF64 little-endian)")
        phoff = struct.unpack_from("<Q", header, 32)[0]
        phentsize, phnum = struct.unpack_from("<HH", header, 54)
        if not (56 <= phentsize <= 256 and 0 < phnum <= 128):
            raise ValueError("unqualified Z3 ELF program headers")
        interpreter = None
        for index in range(phnum):
            handle.seek(phoff + index * phentsize)
            record = handle.read(phentsize)
            if len(record) != phentsize:
                raise ValueError("truncated Z3 ELF program header")
            if struct.unpack_from("<I", record)[0] == 3:  # PT_INTERP
                if interpreter is not None:
                    raise ValueError("multiple ELF interpreters")
                offset = struct.unpack_from("<Q", record, 8)[0]
                size = struct.unpack_from("<Q", record, 32)[0]
                if not (1 <= size <= 512):
                    raise ValueError("unqualified ELF interpreter length")
                handle.seek(offset)
                raw = handle.read(size)
                if len(raw) != size or raw[-1:] != b"\x00":
                    raise ValueError("malformed Z3 ELF interpreter")
                interpreter = raw[:-1].decode("utf-8", errors="strict")
    if interpreter != "/lib64/ld-linux-x86-64.so.2":
        raise ValueError("unsupported Z3 ELF interpreter: " + str(interpreter))

    loader = Path(interpreter).resolve(strict=True)
    if not loader.is_file() or not stat.S_ISREG(loader.stat().st_mode):
        raise ValueError("unqualified ELF loader")
    report = subprocess.run(
        [str(loader), "--list", str(target)], cwd=ROOT,
        text=True, capture_output=True, check=False, timeout=15,
    )
    if report.returncode:
        raise ValueError("ELF loader dependency listing failed: " + report.stderr[-500:])

    # Parse only realized absolute paths, excluding the virtual VDSO.
    libraries: dict[str, str] = {}
    for line in report.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("linux-vdso.so.1 "):
            continue
        # Some glibc runners emit standalone address annotations. They
        # identify no library and must never be treated as dependencies.
        # Only this exact metadata shape may be ignored; "not found" and
        # any unqualified SONAME continue to fail closed below.
        if re.fullmatch(r"\(0x[0-9a-fA-F]+\)", line):
            continue
        # ld.so --list address annotations differ between glibc builds.
        # The actual dependency identity is its resolved absolute pathname,
        # not a formatter-specific "(0x...)" trailing field.
        name = (line.rsplit(" => ", 1)[-1] if " => " in line else line)
        name = name.split(None, 1)[0]
        if not name.startswith("/"):
            # Keep the exact falsifier visible to independent CI reviewers,
            # without printing arbitrary-length loader output or environment.
            printable = re.sub(r"[^\x20-\x7e]", "?", line)[:160]
            raise ValueError(
                "unresolved or nonabsolute Z3 ELF loader dependency: " + repr(printable)
            )
        library = Path(name).resolve(strict=True)
        if not library.is_file() or not stat.S_ISREG(library.stat().st_mode):
            raise ValueError("nonregular Z3 ELF loader dependency")
        with library.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        libraries[str(library)] = digest
    if not libraries or str(loader) not in libraries:
        raise ValueError("incomplete ELF loader-observed dependency listing")
    with target.open("rb") as stream:
        entry_digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {
        "scope": "linux-elf64-x86_64-glibc-ld.so-list-prepost-not-dlopen-or-TOCTOU",
        "entrypointSha256": entry_digest,
        "interpreterPath": str(loader),
        "resolvedLibraries": dict(sorted(libraries.items())),
    }


def qualified_timeout_adapter_fragment() -> dict[str, object]:
    """Source-bound AST *anchor* observation for ONE Python timeout seam.

    R2.1 responsibility: identify model-relevant source anchors, without
    granting an unproved semantic source-to-Lean refinement.
    I = exact Python source & one Option Nat model profile;
    O = anchor observation, unknown code-refinement standing;
    S = task-local inspected source snapshot (no retained mutable state);
    pre = parseable source with matching named methods and anchors;
    post = anchor matches, never a proof of all accepted Python executions;
    inv = caller rebinds, alias mutations and effects are not inferred away;
    eff = read-only source observation; c = AST traversal, bound UNKNOWN;
    epsilon = semantic-model correspondence UNKNOWN;
    prov = exact Git source check by qualified_source_cut, external to this call;
    unfold = existing Lean TimeoutConnection and actual Harness/Gateway methods.
    Raw JSON admission precedes the Lean Option Nat domain: missing timeoutMs
    maps to none, whereas an explicit null is invalid and must be rejected.
    Acceptance: in-memory semantic mutants must never get CODE_REFINED.
    """
    path = "services/harness/src/ordivon_harness/plugin_gateway_effect.py"
    tree = ast.parse((REPO / path).read_text(encoding="utf-8"), filename=path)

    def method(owner: str, name: str) -> ast.FunctionDef:
        cls = [x for x in tree.body if isinstance(x, ast.ClassDef) and x.name == owner]
        if len(cls) != 1:
            raise ValueError("unqualified timeout producer class")
        methods = [x for x in cls[0].body if isinstance(x, ast.FunctionDef) and x.name == name]
        if len(methods) != 1:
            raise ValueError("unqualified timeout producer method")
        return methods[0]

    def canonical(expr: ast.AST) -> str:
        # Python 3.14 and 3.15 differ in whether default AST context fields
        # are printed. Normalize context on a copy, never on the source tree.
        normalized = copy.deepcopy(expr)
        for node in ast.walk(normalized):
            if hasattr(node, "ctx"):
                node.ctx = ast.Load()
        return ast.dump(normalized, include_attributes=False, show_empty=True)

    def expr(source: str) -> str:
        return canonical(ast.parse(source, mode="eval").body)

    def assign(statement: ast.stmt, target: str, value: str) -> bool:
        return (isinstance(statement, ast.Assign)
                and len(statement.targets) == 1
                and canonical(statement.targets[0]) == expr(target)
                and canonical(statement.value) == expr(value))

    lower = method("PluginGatewayExecutionBridge", "_lower_runtime_tool_call")
    model_input = [i for i, x in enumerate(lower.body)
                   if assign(x, "timeout", 'call.arguments.get("timeoutMs")')]
    if len(model_input) != 1:
        raise ValueError("timeout model input binding changed")

    guard = expr('"timeoutMs" in call.arguments and (type(timeout) is not int or timeout < 1 or timeout > self.gateway_grant.max_timeout_ms)')
    guards = [(i, x) for i, x in enumerate(lower.body)
              if isinstance(x, ast.If) and canonical(x.test) == guard]
    if (len(guards) != 1 or guards[0][0] <= model_input[0]
            or len(guards[0][1].body) != 1
            or not isinstance(guards[0][1].body[0], ast.Raise)
            or guards[0][1].orelse):
        raise ValueError("actual Python admission is not the modeled fail-closed precondition")

    # The producer can be the original inline expression or the existing
    # Harness formal-owner extraction confirmed by CrossHair/Z3. These are
    # TWO exact qualified implementations of the SAME Lean Option Nat rule.
    direct = "self.gateway_grant.max_timeout_ms if timeout is None else timeout"
    verified_helper = "_forward_granted_timeout(self.gateway_grant.max_timeout_ms, timeout)"
    inline = [i for i, x in enumerate(lower.body)
              if assign(x, 'execution["timeoutMs"]', direct)]
    extracted = [i for i, x in enumerate(lower.body)
                 if assign(x, 'execution["timeoutMs"]', verified_helper)]
    if len(inline) + len(extracted) != 1:
        raise ValueError("actual Python timeout normalization does not match Lean model")
    producer_index = (inline + extracted)[0]
    if producer_index <= guards[0][0]:
        raise ValueError("actual timeout projection is not guarded")
    if extracted:
        helpers = [x for x in tree.body if isinstance(x, ast.FunctionDef)
                   and x.name == "_forward_granted_timeout"]
        if len(helpers) != 1 or len(helpers[0].body) != 2:
            raise ValueError("verified timeout helper body changed")
        helper = helpers[0]
        if not isinstance(helper.body[-1], ast.Return) or not (
            canonical(helper.body[-1].value) == expr(
                "grant if requested is None else requested"
            )
        ):
            raise ValueError("verified timeout helper changed its exact model")
        doc = ast.get_docstring(helper) or ""
        required = (
            "pre: 1 <= grant <= 900000",
            "pre: requested is None or (1 <= requested <= grant)",
            "post: __return__ == (grant if requested is None else requested)",
            "post: 1 <= __return__ <= grant",
        )
        if any(part not in doc for part in required):
            raise ValueError("verified timeout helper lost formal assumptions")

    # The real Gateway adapter must project exactly the materialized value.
    submit = method("GatewayMcpRuntimeAdapter", "_submit")
    expected = ast.parse('if "timeoutMs" in execution:\n    gateway_args["timeoutMs"] = execution["timeoutMs"]\n').body[0]
    projections = [(i, x) for i, x in enumerate(submit.body)
                   if isinstance(x, ast.If) and canonical(x.test) == expr('"timeoutMs" in execution')]
    if len(projections) != 1 or canonical(projections[0][1]) != canonical(expected):
        raise ValueError("Gateway timeout propagation differs from the modeled identity")

    # Close only the exact post-projection source frame we can mechanically
    # observe. Arbitrary Python calls can mutate dictionaries through aliases;
    # scanning Assign/Delete nodes is not a sound semantic refinement proof.
    expected_return = ast.parse(
        'return ("workspace.exec", {"schemaVersion": 1, '
        '"clientRequestId": request_id, "execution": execution}, request_id)'
    ).body[0]
    after_producer = lower.body[producer_index + 1:]
    if (len(after_producer) != 1
            or canonical(after_producer[0]) != canonical(expected_return)):
        raise ValueError("timeout caller effect frame is not qualified before return")

    expected_dispatch = ast.parse(
        'receipt = self._call("execution.submit", gateway_args)'
    ).body[0]
    after_projection = submit.body[projections[0][0] + 1:]
    if (after_projection
            and canonical(after_projection[0]) == canonical(expected_dispatch)):
        frame = "exact_post_projection_return_and_immediate_gateway_dispatch"
    else:
        # Observe only this exact currently implemented native-Claim barrier.
        # This is an AST syntactic witness, NOT a proof that an arbitrary Port
        # will uphold its authn/issuer/Workspace contract at runtime.
        guarded = ast.parse("""
if self._workspace_admission_required and self._workspace_admission is None:
    raise HarnessWorkspaceAdmissionUnavailable(
        "Gateway execution requires a certified Runtime Workspace Claim"
    )
if self._workspace_admission is not None:
    try:
        admitted = self._workspace_admission.require_effect_ready(
            run_ref=_required_text(self._run_ref, "bound Harness Run"),
            workspace_id=self.grant.workspace_id,
            tool_grant_digest=_required_text(self._grant_digest, "bound Tool Grant"),
            runtime_operation="workspace.exec",
            client_request_id=request_id,
        )
    except HarnessWorkspaceAdmissionUnavailable:
        raise
    except Exception as error:
        raise HarnessWorkspaceAdmissionUnavailable(
            f"Gateway Workspace qualification unavailable: {type(error).__name__}"
        ) from error
    if admitted is not None:
        raise HarnessWorkspaceAdmissionUnavailable(
            "Gateway Workspace Port returned an unauthenticated caller token"
        )
""").body
        if (len(after_projection) < 3
                or canonical(after_projection[0]) != canonical(guarded[0])
                or canonical(after_projection[1]) != canonical(guarded[1])
                or canonical(after_projection[2]) != canonical(expected_dispatch)):
            raise ValueError("timeout Gateway effect frame changed before dispatch")
        frame = "exact_post_projection_native_claim_guard_then_gateway_dispatch"

    return {
        "scope": "source_ast_python_option_timeout_and_gateway_projection_only",
        "producerPath": path,
        "model": "OrdivonR21.TimeoutConnection.modeledBehavior",
        "sourceAstAnchorsObserved": True,
        "effectFrameObserved": frame,
        # Even this stronger exact frame is only a bounded source observation.
        # It does not prove Python control-flow/data-flow semantics, alias
        # behavior before the frame, or source-to-Lean implementation refinement.
        "codeFragmentRefined": False,
        "sourceRefinementStanding": "UNKNOWN",
        "runtimeRustRefined": False,
        "installedCurrentness": "UNKNOWN",
    }


def require_unmodified_elf_loader_environment(
        overrides: dict[str, str] | None = None) -> None:
    """Reject unqualified Linux loader controls for actual proof children.

    This observes the *current* Python process environment only. It cannot
    undo an inherited preload already executed before this process started,
    attest the system loader, or establish transitive library closure.
    """
    altered = sorted(name for name in (set(os.environ) | set(overrides or {}))
                     if name.startswith("LD_"))
    if altered:
        raise ValueError(
            "unqualified ELF loader environment (LD_*): " + ", ".join(altered)
        )


def run(label: str, args: list[str], *, input_text: str | None = None,
        expected_rc: int = 0, must_contain: str | None = None,
        timeout: int = 95, env_overlay: dict[str, str] | None = None) -> dict[str, object]:
    require_unmodified_elf_loader_environment(env_overlay)
    command_env = ({**os.environ, **env_overlay} if env_overlay is not None else None)
    p = subprocess.run(args, cwd=ROOT, input=input_text, text=True,
                       capture_output=True, check=False, timeout=timeout, env=command_env)
    combined = p.stdout + "\n" + p.stderr
    if p.returncode != expected_rc or (
        must_contain is not None and must_contain not in combined
    ):
        raise AssertionError(
            f"{label}: rc {p.returncode} expected {expected_rc}, "
            f"must contain {must_contain!r}; {combined[-1900:]}"
        )
    return {"probe": label, "result": "PASS", "rc": p.returncode}


def qualify_alloy_sat_witness(output: str) -> int:
    """Only a real finite Alloy instance can satisfy the positive SAT probe.

    An empty result or a printable JSON field name is not a model witness.
    This checks the native Alloy CLI output shape, not model-to-code refinement.
    """
    try:
        payload = json.loads(output)
    except (TypeError, ValueError) as exc:
        raise ValueError("Alloy SAT witness must be structured JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("Alloy SAT witness must be a JSON object")
    instances = payload.get("instances")
    if not isinstance(instances, list) or not instances:
        raise ValueError("Alloy positive SAT probe has no model instance")
    for instance in instances:
        if (not isinstance(instance, dict)
                or type(instance.get("state")) is not int
                or not isinstance(instance.get("values"), dict)):
            raise ValueError("Alloy SAT witness contains an invalid instance")
    return len(instances)


def main() -> None:
    require_unmodified_elf_loader_environment()
    source_before = qualified_source_cut()
    fragment = qualified_timeout_adapter_fragment()
    tools_before = qualified_tool_binaries()
    alloy_resources_before = qualified_alloy_runtime_resources(tools_before["alloy"]["path"])
    z3_elf_before = observed_z3_elf_dependencies(Path(tools_before["z3"]["path"]))
    if z3_elf_before["entrypointSha256"] != tools_before["z3"]["sha256"]:
        raise ValueError("Z3 ELF entrypoint differs from selected mise executable")

    def executable(name: str) -> str:
        return tools_before[name]["path"]

    probes: list[dict[str, object]] = []
    source = ROOT / "RecursiveLegoRefinement.lean"
    variation = ROOT / "RecursiveLegoVariationFrame.lean"
    retirement_challenge = ROOT / "RecursiveLegoRetirementChallenge.lean"
    composition = REPO / "packages/composition/formal"
    composition_proofs = {
        composition / "ClaimSupport.lean": ("claim support and withdrawal", "claim support"),
        composition / "ManifestGoal.lean": ("manifest goal navigation", "manifest goal navigation"),
    }
    media_proof = REPO / "capabilities/media/formal/MediaNativeProcessingAdmission.lean"
    media_library_proof = REPO / "capabilities/media/formal/CreativeLibraryAcceptance.lean"
    media_timed_text_proof = REPO / "capabilities/media/formal/TimedTextDeliveryPrecision.lean"
    media_output_proof = REPO / "capabilities/media/formal/ProductionOutputByteIdentity.lean"
    media_dependency_proof = REPO / "capabilities/media/formal/ProductionDependencyImpact.lean"
    media_archive_visual_proof = REPO / "capabilities/media/formal/ArchiveVisualSourcePreservation.lean"
    for proof_file in (source, variation, retirement_challenge, *composition_proofs, media_proof,
                       media_library_proof, media_output_proof, media_dependency_proof,
                       media_archive_visual_proof, media_timed_text_proof):
        if re.search(r"\b(sorry|admit|axiom)\b", proof_file.read_text()):
            raise AssertionError("Unproved Lean shortcut in source")
    with tempfile.TemporaryDirectory(prefix="ordivon-formal-falsifiers-") as d:
        tmp = Path(d)
        core_olean = tmp / "RecursiveLegoRefinement.olean"
        probes.append(run("Lean kernel R2.1 relational composition",
                          [executable("lean"), "-o", str(core_olean), str(source)]))
        # Recheck the serialized kernel declarations independently of the
        # elaboration process. Normal mode checks OUR modules against the
        # separately rechecked core/imports; --fresh on all Lean imports can
        # exceed the runtime cap without improving this bounded source duty.
        qualified_lean_path = str(Path(executable("lean")).parent) + os.pathsep + os.environ.get("PATH", "")
        checker_env = {"LEAN_PATH": str(tmp), "PATH": qualified_lean_path}
        probes.append(run(
            "Leanchecker replays R2.1 core declarations",
            [executable("leanchecker"), "RecursiveLegoRefinement"],
            env_overlay=checker_env, timeout=40,
        ))
        variation_olean = tmp / "RecursiveLegoVariationFrame.olean"
        probes.append(run(
            "Lean kernel qualified variation frame and countermodels",
            [executable("lean"), "-o", str(variation_olean), str(variation)],
            env_overlay=checker_env,
        ))
        probes.append(run(
            "Lean kernel consumer-owned R2.1 retirement closure challenge",
            [executable("lean"), "-DwarningAsError=true", "-o",
             str(tmp / "RecursiveLegoRetirementChallenge.olean"),
             str(retirement_challenge)],
            env_overlay=checker_env,
            must_contain=(
                "'OrdivonR21.NativeRetirementChallenge."
                "remove_only_if_all_consumer_closure_premises_hold' "
                "does not depend on any axioms"
            ),
        ))
        probes.append(run(
            "Leanchecker replays consumer-owned retirement challenge",
            [executable("leanchecker"), "RecursiveLegoRetirementChallenge"],
            env_overlay=checker_env, timeout=40,
        ))
        probes.append(run(
            "Leanchecker replays R2.1 variation declarations",
            [executable("leanchecker"), "RecursiveLegoVariationFrame"],
            env_overlay=checker_env, timeout=40,
        ))
        for module, (kernel_label, replay_label) in composition_proofs.items():
            if module.relative_to(REPO).as_posix() not in source_before["sourceBlobs"]:
                raise ValueError(f"Composition proof outside the qualified source cut: {module}")
            probes.append(run(
                f"Lean kernel Composition {kernel_label}",
                [executable("lean"), "-DwarningAsError=true", f"--root={module.parent}",
                 "-o", str(tmp / module.with_suffix(".olean").name), str(module)],
                env_overlay=checker_env,
            ))
            probes.append(run(
                f"Leanchecker replays Composition {replay_label}",
                [executable("leanchecker"), module.stem],
                env_overlay=checker_env, timeout=40,
            ))
        # Actual known dishonest proof: elaborator's skipKernelTC and
        # #print axioms both pass; post-elaboration leanchecker MUST reject.
        # This is a disposable test file and never a production proof input.
        forged = tmp / "R21ForgedKernel.lean"
        forged.write_text(
            "import Lean\n"
            "open Lean Elab Tactic\n"
            'elab "r21_cheat" : tactic => do\n'
            "  let goal ← getMainGoal\n"
            "  goal.assign (mkConst ``True.intro)\n"
            "  replaceMainGoal []\n"
            "set_option debug.skipKernelTC true in\n"
            "theorem fake_consumer_proof : False := by r21_cheat\n"
            "#print axioms fake_consumer_proof\n"
        )
        probes.append(run(
            "Lean compiler accepts forged axiom-free proof when kernel skipped",
            [executable("lean"), f"--root={tmp}", "-o",
             str(tmp / "R21ForgedKernel.olean"), str(forged)],
            must_contain="'fake_consumer_proof' does not depend on any axioms",
            env_overlay=checker_env,
        ))
        probes.append(run(
            "Leanchecker rejects forged false declaration",
            [executable("leanchecker"), "R21ForgedKernel"],
            expected_rc=1, must_contain="declaration type mismatch",
            env_overlay=checker_env, timeout=40,
        ))
        probes.append(run("Lean kernel Media processing admission model",
                          [executable("lean"), str(media_proof)]))
        probes.append(run("Lean kernel Media Creative Library Catalog acceptance",
                          [executable("lean"), str(media_library_proof)]))
        probes.append(run("Lean kernel Media TimedText delivery precision",
                          [executable("lean"), str(media_timed_text_proof)]))
        probes.append(run("Lean kernel Media Output byte identity",
                          [executable("lean"), str(media_output_proof)]))
        probes.append(run("Lean kernel Media dependency impact model",
                          [executable("lean"), str(media_dependency_proof)]))
        probes.append(run("Lean kernel Media archive visual relation conservation",
                          [executable("lean"), str(media_archive_visual_proof)]))
        # Check all three FP queries, including the historical NaN
        # counterexample. Z3 process success by itself is not a proof.
        media_fp = REPO / "capabilities/media/formal/LoudnessProfileSafety.smt2"
        fp_check = subprocess.run(
            [executable("z3"), "-smt2", str(media_fp)], check=False,
            capture_output=True, text=True, timeout=30,
        )
        if fp_check.returncode or fp_check.stdout.strip().splitlines() != [
                "sat", "unsat", "sat"]:
            raise AssertionError(
                "Media loudness FP model SAT/UNSAT/nonvacuity mismatch: "
                + (fp_check.stdout + fp_check.stderr)[-1800:]
            )
        probes.append({"probe": "Z3 IEEE-754 Media loudness profile model",
                       "result": "PASS", "rc": 0})
        bad_lean = tmp / "Invalid.lean"
        bad_lean.write_text("theorem falseClaim (p : Prop) : p := by\n  exact True.intro\n")
        probes.append(run("Lean rejects false theorem", [executable("lean"), str(bad_lean)],
                          expected_rc=1, must_contain="Type mismatch"))
        sat = "(set-logic QF_LIA)\n(declare-const x Int)\n(assert (> x 5))\n(check-sat)\n"
        unsat = sat.replace("(check-sat)", "(assert (< x 3))\n(check-sat)")
        for name, cmd in (("Z3", [executable("z3"), "-in"]),
                          ("cvc5", [executable("cvc5"), "--lang", "smt2", "--incremental"])):
            for formula, expected in ((sat, "sat"), (unsat, "unsat")):
                p = subprocess.run(cmd, check=False, input=formula, text=True,
                                   capture_output=True, timeout=30)
                if p.returncode or p.stdout.strip() != expected:
                    raise AssertionError((name, expected, p.stdout, p.stderr))
                probes.append({"probe": f"{name}: {expected}", "result": "PASS",
                               "rc": p.returncode})
        probes.append(run("Verus Rust proof", [executable("verus"), str(ROOT / "Proof.rs")],
                          must_contain="1 verified, 0 errors"))
        bad_verus = tmp / "Invalid.rs"
        bad_verus.write_text(
            "use vstd::prelude::*;\nverus! {\n"
            "proof fn incorrect(x: int) ensures x > x {}\n}\nfn main() {}\n")
        probes.append(run("Verus rejects false postcondition",
                          [executable("verus"), str(bad_verus)], expected_rc=1,
                          must_contain="postcondition not satisfied"))
        probes.append(run("Dafny method proof", [executable("dafny"), "verify",
                           str(ROOT / "Proof.dfy")],
                          must_contain="1 verified, 0 errors"))
        bad_dafny = tmp / "Invalid.dfy"
        bad_dafny.write_text("method Inc(x: int) returns (y: int)\n"
                             "  ensures y > x + 10\n{ y := x + 1; }\n")
        probes.append(run("Dafny rejects false postcondition",
                          [executable("dafny"), "verify", str(bad_dafny)],
                          expected_rc=4, must_contain="1 error"))
        probes.append(run("Kani native Rust bounded proof",
                          [executable("kani"), str(ROOT / "ProofKani.rs")],
                          must_contain="VERIFICATION:- SUCCESSFUL", timeout=90))
        bad_kani = tmp / "InvalidKani.rs"
        bad_kani.write_text(chr(10).join([
            "#[kani::proof]",
            "fn failing() {",
            " let a: u8 = kani::any();",
            " assert!(a < 255);",
            "}",
            "",
        ]))
        faulty = subprocess.run(
            [executable("kani"), str(bad_kani)], check=False, capture_output=True, text=True, timeout=90
        )
        if faulty.returncode == 0 or "VERIFICATION:- FAILED" not in (
            faulty.stdout + faulty.stderr
        ):
            raise AssertionError(
                "Kani failed to reject a reachable false assertion: " +
                (faulty.stdout + faulty.stderr)[-1600:]
            )
        probes.append({"probe": "Kani rejects reachable assertion failure",
                       "result": "PASS", "rc": faulty.returncode})
        probes.append(run("Quint typed state machine",
                          [executable("quint"), "typecheck", str(ROOT / "Proof.qnt")]))
        bad_quint = tmp / "Invalid.qnt"
        bad_quint.write_text("module Proof {\n  val wrong = 1 + true\n}\n")
        bad = subprocess.run([executable("quint"), "typecheck", str(bad_quint)], check=False,
                             capture_output=True, text=True, timeout=45)
        if bad.returncode == 0:
            raise AssertionError("Quint accepted an ill-typed integer + boolean")
        probes.append({"probe": "Quint rejects type error", "result": "PASS",
                       "rc": bad.returncode})
        alloy = subprocess.run([executable("alloy"), "exec", "-o", "-", "-t", "json",
                                str(ROOT / "Proof.als")], check=False,
                               capture_output=True, text=True, timeout=95)
        if alloy.returncode:
            raise AssertionError("Alloy positive SAT execution failed: " +
                                 (alloy.stdout + alloy.stderr)[-1200:])
        # Keep the existing three-field proof receipt consumed by protected CI.
        # SAT instance non-vacuity is an admission condition, not a new schema.
        qualify_alloy_sat_witness(alloy.stdout)
        probes.append({"probe": "Alloy finite SAT model", "result": "PASS",
                       "rc": alloy.returncode})
    source_after = qualified_source_cut()
    if source_after != source_before:
        raise ValueError("Git formal SourceCut changed during toolchain checks")
    tools_after = qualified_tool_binaries()
    if tools_after != tools_before:
        raise ValueError("mise verifier executable identity changed during checks")
    if qualified_alloy_runtime_resources(tools_after["alloy"]["path"]) != alloy_resources_before:
        raise ValueError("Alloy/JVM runtime code inputs changed during checks")
    z3_elf_after = observed_z3_elf_dependencies(Path(tools_after["z3"]["path"]))
    if z3_elf_after != z3_elf_before:
        raise ValueError("Z3 ELF resolved dependency changed during proof checks")
    print(json.dumps({
        "kind": "source-scoped-native-formal-toolchain-check",
        "status": "PASS", "probes": probes, "count": len(probes),
        "sourceQualification": "EXACT_GIT_BLOBS_CHECKED_PRE_AND_POST",
        "sourceCut": source_before["gitHead"],
        "gitObjectFormat": source_before["gitObjectFormat"],
        "sourceBlobs": source_before["sourceBlobs"],
        "toolQualification": "MISE_RESOLVED_EXECUTABLE_SHA256_PRE_AND_POST",
        "toolBinaries": tools_before,
        "toolResources": alloy_resources_before,
        "z3ObservedElfDependencies": z3_elf_before,
        "proofReuseAdmissible": False,
        "sourceFragmentRefinement": fragment,
        "implementationRefinement": "UNKNOWN",
        "installedCurrentness": "UNKNOWN",
        "limitations": [
            "Lean terms are mathematical model proofs, not implementation refinement",
            "Same-toolchain leanchecker replays project declarations against imported environments, not a fresh external kernel or complete import closure",
            "Quint typecheck is not Apalache/TLC model verification",
            "No tool PASS is an installed or domain acceptance witness",
            "SMT answers are cross-solver results for the stated QF_LIA formula only",
            "Git pre/post snapshots cannot exclude transient mutate-and-restore",
            "mise executable SHA-256 binds entrypoints, not their dynamic libraries or plugins",
            "Z3 ELF loader --list records a scoped pre/post resolved library snapshot only; "
            "dlopen, child tools and loader TOCTOU are not observed or qualified",
            "LD_* environment override rejection is a live-process admission condition, "
            "not pre-exec loader attestation, full dependency closure or time continuity",
        ],
    }, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    if sys.argv[1:] == ["--verus-toolchain"]:
        print(selected_verus_toolchain())
    else:
        main()
