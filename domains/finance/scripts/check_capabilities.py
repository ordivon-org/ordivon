"""Check the installed Capital environment against its exact dependency lock."""
import importlib.metadata as metadata
import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path

modules = {
    "numpy": "numpy",
    "scipy": "scipy",
    "scikit-learn": "sklearn",
    "pyarrow": "pyarrow",
    "pytest": "pytest",
    "websockets": "websockets",
    "psycopg": "psycopg",
}
# The committed lock is the exact delivery identity, not a second handwritten
# version table. Refuse ambiguous package variants rather than guessing which
# branch a different carrier installed.
try:
    lock = tomllib.loads(Path("uv.lock").read_text(encoding="utf-8"))
    python_pin = re.fullmatch(r"==(\d+\.\d+\.\d+)", lock["requires-python"])
    if not python_pin:
        raise ValueError("expected one exact Python pin")
    packages = lock["package"]
    expected = {}
    for dist in modules:
        matches = [p["version"] for p in packages if p["name"] == dist]
        if len(matches) != 1 or not isinstance(matches[0], str) or not matches[0]:
            raise ValueError(f"expected one locked version for {dist}")
        expected[dist] = matches[0]
except (OSError, ValueError, KeyError, TypeError) as exc:
    raise SystemExit(f"invalid Capital dependency lock: {exc}") from exc
missing = [dist for dist, mod in modules.items() if importlib.util.find_spec(mod) is None]
versions = {dist: metadata.version(dist) for dist in expected if dist not in missing}
print(json.dumps({
    "python": sys.version.split()[0],
    "marketOwnedPythonModules": {dist: dist not in missing for dist in modules},
    "versions": versions,
}, sort_keys=True))
if ".".join(map(str, sys.version_info[:3])) != python_pin[1]:
    raise SystemExit(
        f"unexpected Market Python version: required={python_pin[1]} actual={sys.version.split()[0]}"
    )
# Installed PG client is a qualified capability, not evidence that the
# physical Capital store has completed its one-writer consumer cutover.
print(json.dumps({
    "databaseOwner": "PostgreSQL",
    "postgresClient": versions.get("psycopg"),
    "installedCutover": "PENDING",
}, sort_keys=True))
if missing:
    raise SystemExit("missing Market-owned modules: " + ", ".join(missing))
drift = {dist: (expected[dist], versions[dist]) for dist in expected if versions[dist] != expected[dist]}
if drift:
    raise SystemExit("Market dependency version drift: " + repr(drift))
