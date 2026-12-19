#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from artifact_core.contracts import FileCommitment, sha256_file
from artifact_core.json_validation import load_json
from artifact_verifiers.cad_geometry import compare, compare_readers, contract_failures

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "artifact-delivery/cad-toolchain-r1.lock.json"


def fact(p: Path):
    commitment = FileCommitment.from_path(p)
    # Preserve the caller's path spelling and the existing CAD receipt shape.
    return {"path": str(p), "sha256": commitment.sha256, "size": commitment.size}


def load_lock():
    return json.loads(LOCK.read_text())


def parse_last_json(text: str) -> dict[str, Any]:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    return value
            except Exception:
                pass
    raise ValueError("no JSON object in tool output")


def verify_step_solid(
    subject: Path, contract_path: Path, evidence_directory: Path
) -> dict[str, Any]:
    evidence_directory.mkdir(parents=True, exist_ok=True)
    failures = []
    if not subject.is_file():
        return {"status": "FAIL", "failures": ["STEP subject is not a regular file"]}
    try:
        c = load_json(contract_path)
    except Exception as e:
        return {"status": "FAIL", "failures": [f"contract unreadable: {e}"]}
    failures += contract_failures(c)
    lock = load_lock()
    free = lock["freecad"]
    occ = lock["occtInspector"]
    root = Path(free["rootPath"])
    cmd = root / free["freecadCmdPath"]
    part_module = root / free["partModulePath"]
    app_lib = root / free["freecadAppLibraryPath"]
    base_lib = root / free["freecadBaseLibraryPath"]
    inspector = Path(occ["path"])
    source = ROOT / occ["sourcePath"]
    for p, n in (
        (cmd, "FreeCAD CLI"),
        (part_module, "FreeCAD Part module"),
        (app_lib, "FreeCAD App library"),
        (base_lib, "FreeCAD Base library"),
        (inspector, "OCCT inspector"),
        (source, "OCCT inspector source"),
    ):
        if not p.is_file():
            failures.append(f"required external tool unavailable: {n} {p}")
    if not failures:
        native_package = subprocess.run(
            ["/usr/bin/pacman", "-Q", "--", "freecad"],
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
        if (
            free.get("provider") != "arch-alpm"
            or native_package.returncode != 0
            or native_package.stdout.strip() != free.get("package")
        ):
            failures.append("system FreeCAD package identity differs from lock")
        for provider_file in (cmd, part_module, app_lib, base_lib):
            owner = subprocess.run(
                ["/usr/bin/pacman", "-Qqo", "--", str(provider_file)],
                text=True,
                capture_output=True,
                check=False,
                timeout=15,
            )
            if (
                provider_file.resolve() != provider_file
                or not provider_file.is_relative_to(root)
                or owner.returncode != 0
                or owner.stdout.strip() != "freecad"
            ):
                failures.append("locked FreeCAD executable or module not owned by ALPM FreeCAD package")
        locked = (
            (cmd, free["freecadCmdSha256"], "FreeCAD CLI"),
            (part_module, free["partModuleSha256"], "FreeCAD Part module"),
            (app_lib, free["freecadAppLibrarySha256"], "FreeCAD App library"),
            (base_lib, free["freecadBaseLibrarySha256"], "FreeCAD Base library"),
            (inspector, occ["binarySha256"], "OCCT inspector binary"),
            (source, occ["sourceSha256"], "OCCT inspector source"),
        )
        for path, expected, label in locked:
            if sha256_file(path) != expected:
                failures.append(f"{label} digest differs from lock")
        package = subprocess.run(
            ["/usr/bin/pacman", "-Q", "opencascade"],
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
        if package.returncode != 0 or package.stdout.strip() != occ["occtPackage"]:
            failures.append("system Open CASCADE package identity differs from lock")
    if failures:
        return {"status": "FAIL", "failures": failures}
    occ_proc = subprocess.run(
        [str(inspector), str(subject)], text=True, capture_output=True, check=False, timeout=60
    )
    try:
        occ_json = parse_last_json(occ_proc.stdout)
    except Exception as e:
        occ_json = {"status": "FAIL", "parseError": str(e), "raw": occ_proc.stdout[-2000:]}
    (evidence_directory / "occt-readback.json").write_text(
        json.dumps(occ_json, indent=2, sort_keys=True) + "\n"
    )
    if occ_proc.returncode != 0 or occ_json.get("status") != "PASS":
        failures.append("system OCCT STEP/BRep readback failed")
    script = evidence_directory / "freecad-readback.py"
    script.write_text(
        "import json,os,Part\nshape=Part.read(os.environ['ARTIFACT_CAD_STEP_SUBJECT'])\nb=shape.BoundBox\nprint(json.dumps({'status':'PASS','valid':shape.isValid(),'solids':len(shape.Solids),'faces':len(shape.Faces),'edges':len(shape.Edges),'volumeMm3':shape.Volume,'areaMm2':shape.Area,'bboxMm':{'xmin':b.XMin,'ymin':b.YMin,'zmin':b.ZMin,'xmax':b.XMax,'ymax':b.YMax,'zmax':b.ZMax}},sort_keys=True))\n"
    )
    env = os.environ.copy()
    env["ARTIFACT_CAD_STEP_SUBJECT"] = str(subject)
    for override in ("LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH"):
        env.pop(override, None)
    free_proc = subprocess.run(
        [str(cmd), str(script)], text=True, capture_output=True, check=False, timeout=90, env=env
    )
    try:
        free_json = parse_last_json(free_proc.stdout)
    except Exception as e:
        free_json = {"status": "FAIL", "parseError": str(e), "raw": free_proc.stdout[-2000:]}
    (evidence_directory / "freecad-readback.json").write_text(
        json.dumps(free_json, indent=2, sort_keys=True) + "\n"
    )
    if free_proc.returncode != 0 or free_json.get("status") != "PASS":
        failures.append("FreeCAD native STEP readback failed")
    if occ_json.get("status") == "PASS":
        failures += compare(occ_json, c, "OCCT")
    if free_json.get("status") == "PASS":
        failures += compare(free_json, c, "FreeCAD")
    if occ_json.get("status") == "PASS" and free_json.get("status") == "PASS":
        failures += compare_readers(occ_json, free_json, c)
    return {
        "schemaVersion": 1,
        "kind": "artifact-cad-step-solid-verification",
        "status": "PASS" if not failures else "FAIL",
        "subject": fact(subject),
        "contract": fact(contract_path),
        "tools": {
            "freecad": {
                "provider": free["provider"],
                "path": str(cmd.resolve()),
                "sha256": free["freecadCmdSha256"],
                "package": free["package"],
                "command": fact(cmd),
                "partModule": fact(part_module),
                "appLibrary": fact(app_lib),
                "baseLibrary": fact(base_lib),
                "version": free["version"],
            },
            "occtInspector": {
                "path": str(inspector.resolve()),
                "sha256": occ["binarySha256"],
                "binary": fact(inspector),
                "source": fact(source),
                "occtPackage": occ["occtPackage"],
            },
        },
        "occtReadback": occ_json,
        "freecadReadback": free_json,
        "failures": failures,
        "boundary": "PASS proves exact STEP bytes import as a valid single-solid BREP through the locked ALPM FreeCAD command and separate system OCCT inspector, and both readbacks match the request-bound metric topology/bbox/volume contract. FreeCAD and the system inspector share OCCT lineage, so PASS is not cross-kernel proof and does not prove feature-history preservation, assemblies, PMI/GD&T, BIM, manufacturing feasibility, tolerances, safety or fitness.",
    }


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("input", type=Path)
    ap.add_argument("--contract", type=Path, required=True)
    ap.add_argument("--evidence-directory", type=Path)
    ap.add_argument("--output", type=Path)
    a = ap.parse_args()
    ev = (a.evidence_directory or Path("out/artifact-cad-step")).resolve()
    r = verify_step_solid(a.input.resolve(), a.contract.resolve(), ev)
    t = json.dumps(r, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    if a.output:
        a.output.parent.mkdir(parents=True, exist_ok=True)
        a.output.write_text(t)
    else:
        print(t, end="")
    return 0 if r.get("status") == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
