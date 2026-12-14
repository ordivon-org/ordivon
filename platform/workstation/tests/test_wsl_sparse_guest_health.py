import ast
import json
import os
import runpy
import subprocess
import sys
from itertools import product
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "workstation/providers/wsl_sparse_guest_health.py"


def test_guest_health_observation_law(monkeypatch, capsys):
    # The actual entrypoint is exercised against a closed, read-only observation boundary.
    tree = ast.parse(SCRIPT.read_text())
    process_calls = {
        (n.func.value.id, n.func.attr)
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
        and isinstance(n.func.value, ast.Name)
        and n.func.value.id in {"os", "subprocess"}
    }
    assert process_calls == {("os", "statvfs"), ("subprocess", "run")}
    main = runpy.run_path(str(SCRIPT))["main"]
    namespace = main.__globals__
    mount, host, source = "/fixture/guest", "/fixture/host", "/dev/fixture"
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--mount", mount, "--host-storage", host])
    def statvfs(path):
        assert path == host
        return SimpleNamespace(f_bavail=17, f_frsize=4096)
    monkeypatch.setitem(namespace, "os", SimpleNamespace(environ=os.environ, statvfs=statvfs))

    expected_commands = (
        ("/usr/bin/findmnt", "-n", "-T", mount, "-o", "SOURCE,FSTYPE,OPTIONS"),
        ("/usr/bin/tune2fs", "-l", source),
        ("/usr/bin/dmesg", "--color=never"),
    )
    truth = {
        (True, True): "SPARSE_INCIDENT",
        (True, False): "SPARSE_INCIDENT",
        (False, False): "INTEGRITY_UNKNOWN",
        (False, True): "SPARSE_HEALTHY",
    }
    for (options, rw), (state, clean), error_count, ds in product(
        (("rw,relatime", True), ("ro", False), ("rw,ro", False), ("relatime", False)),
        (("clean", True), ("CLEAN", True), ("errors", False)),
        (None, 0, 1, 25),
        (0, 1, 4),
    ):
        calls = []
        error_lines = [f"EXT4-fs error: observation {i}" for i in range(error_count or 0)]
        results = (
            f"{source} ext4 {options}\n",
            f"Filesystem state: {state}\n",
            "\n".join(["unrelated observation", *error_lines]),
        )
        def observe(args, **kwargs):
            index = len(calls)
            assert index < len(expected_commands) and args == expected_commands[index]
            assert kwargs["check"] and kwargs["text"] and kwargs["env"]["LC_ALL"] == "C"
            calls.append(args)
            if index == 2 and error_count is None:
                raise subprocess.CalledProcessError(1, args)
            return subprocess.CompletedProcess(args, 0, stdout=results[index])

        monkeypatch.setitem(namespace, "subprocess", SimpleNamespace(
            run=observe, PIPE=subprocess.PIPE, CalledProcessError=subprocess.CalledProcessError,
        ))
        monkeypatch.setitem(namespace, "d_states", lambda: ds)
        exit_code = main()
        assert calls == list(expected_commands)
        receipt = json.loads(capsys.readouterr().out)
        expected = truth[(not rw or bool(error_count), clean and error_count is not None)]
        assert receipt["standing"] == expected
        assert exit_code == (0 if expected == "SPARSE_HEALTHY" else 2)
        assert receipt["guest"] == {
            "mount": mount, "source": source, "fstype": "ext4", "options": options,
            "readWrite": rw, "filesystemState": state, "kernelErrorObservable": error_count is not None,
            "relevantKernelErrorCount": min(error_count or 0, 20),
            "relevantKernelErrorTail": error_lines[-20:],
            "dStateCount": ds, "dStateStanding": "PRESENT_SINGLE_SAMPLE" if ds else "NONE_OBSERVED",
        }
        assert receipt["advisories"] == (["D_STATE_PRESENT_SINGLE_SAMPLE"] if ds else [])
        assert receipt["hostProjection"] == {"path": host, "freeBytes": 17 * 4096}
