"""The existing cross-domain acceptance consumer uses native distribution metadata."""

import json
import subprocess
import sys
from importlib.metadata import distribution
from importlib.resources import files
from zipfile import ZipFile

from test_cognitive_circuit_r1 import valid_manifest
from test_interface_contract_r2 import direct_observation, expectation
from test_successor_contract_r1 import valid_contract

from ordivon_composition import (
    compile_manifest,
    compile_successor_contract,
    evaluate_interface,
)


def test_standard_native_acceptance_is_discoverable_and_callable(capsys):
    dist = distribution("ordivon-composition")
    (entry,) = dist.entry_points.select(
        group="console_scripts", name="ordivon-standard-native-acceptance"
    )
    assert entry.load()() == 0
    result = json.loads(capsys.readouterr().out)
    assert result["standing"] == "PASS_CROSS_DOMAIN_DOGFOOD"
    assert {case["caseId"] for case in result["cases"]} == {
        "research",
        "runtime",
        "game",
    }
    assert result["universalVerdictNormalizationApplied"] is False


def test_native_schema_consumers_do_not_require_extracted_package_paths(tmp_path):
    """Package resources, unlike source carriers, may reside in a ZIP loader."""
    archive = tmp_path / "composition.zip"
    root = files("ordivon_composition")

    def copy_resources(folder, prefix, target):
        for entry in folder.iterdir():
            name = f"{prefix}/{entry.name}"
            if entry.is_dir() and entry.name != "__pycache__":
                copy_resources(entry, name, target)
            elif entry.is_file() and entry.name.endswith((".py", ".json")):
                target.writestr(name, entry.read_bytes())

    with ZipFile(archive, "w") as target:
        copy_resources(root, "ordivon_composition", target)

    inputs = [valid_manifest(), direct_observation(), expectation(), valid_contract()]
    expected = [
        compile_manifest(inputs[0]),
        evaluate_interface(inputs[1], inputs[2]),
        compile_successor_contract(inputs[3]),
    ]
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            """
import json
import sys
sys.path.insert(0, sys.argv[1])
import ordivon_composition as package
assert package.__file__.startswith(sys.argv[1] + "/")
manifest, observation, expectation, successor = json.load(sys.stdin)
print(json.dumps([
    package.compile_manifest(manifest),
    package.evaluate_interface(observation, expectation),
    package.compile_successor_contract(successor),
]))
""",
            str(archive),
        ],
        input=json.dumps(inputs),
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == expected
