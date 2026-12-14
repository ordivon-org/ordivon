from __future__ import annotations

import json
import pathlib
import re
import subprocess
import tomllib

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[3]
_PNPM_PROJECTS = (_REPO / "domains" / "game", _REPO / "capabilities" / "media")


def _project_pnpm_version(root: pathlib.Path) -> str:
    manager = json.loads((root / "package.json").read_text())["packageManager"]
    assert isinstance(manager, str) and manager.startswith("pnpm@"), (root, manager)
    declared = manager.removeprefix("pnpm@")
    mise_path = root / "mise.toml"
    if not mise_path.is_file():
        mise_path = root / ".mise.toml"
    pinned = tomllib.loads(mise_path.read_text())["tools"]["pnpm"]
    assert pinned == declared, (root, pinned, declared)
    return declared


@pytest.mark.parametrize("project", _PNPM_PROJECTS, ids=lambda root: root.name)
def test_project_package_manager_matches_mise(project: pathlib.Path) -> None:
    _project_pnpm_version(project)


@pytest.mark.workstation_host
def test_pnpm_first_path_uses_mise_and_project_package_manager() -> None:
    pnpm = pathlib.Path("/root/tools/bin/pnpm")
    assert pnpm.is_symlink(), "pnpm compatibility path is not externally managed"
    assert pnpm.resolve() == pathlib.Path("/usr/bin/mise"), pnpm.resolve()
    config_path = pathlib.Path("/root/.config/mise/config.toml")
    config = config_path.read_text()
    assert 'idiomatic_version_file_enable_tools = ["node", "pnpm"]' in config
    deployed_mise = tomllib.loads(config)
    assert deployed_mise["settings"]["trusted_config_paths"] == [
        "/root/projects/ordivon/domains/game",
        "/root/projects/ordivon/capabilities/media",
    ]

    for root in _PNPM_PROJECTS:
        declared_version = _project_pnpm_version(root)
        cp = subprocess.run(
            [str(pnpm), "--version"], cwd=root, check=False, text=True,
            capture_output=True, timeout=15,
        )
        assert cp.returncode == 0, cp.stderr or cp.stdout
        assert cp.stdout.strip() == declared_version, (str(root), cp.stdout, cp.stderr)


@pytest.mark.workstation_host
def test_bash_login_and_nonlogin_match_home_manager_policy() -> None:
    # The candidate Home Manager source defines one value; both Bash modes
    # and both Nix consumers must share it.
    flake = pathlib.Path(__file__).resolve().parents[1] / "workstation/nix"
    expected_path = subprocess.check_output(
        ["/usr/bin/nix", "--extra-experimental-features", "nix-command flakes",
         "eval", "--offline", "--no-write-lock-file", "--raw",
         f"path:{flake}#homeConfigurations.root.config.programs.bash.sessionVariables.PATH"],
        text=True, timeout=60,
    ).strip()
    parts = expected_path.split(":")
    assert parts[:3] == [
        "/root/.local/share/mise/shims", "/root/tools/bin", "/root/.cargo/bin"
    ]
    assert all(parts) and len(parts) == len(set(parts)), parts
    probe = r"""printf 'PATH=%s\nEDITOR=%s\nVISUAL=%s\nPROJECTS=%s\nHISTFILE=%s\nHISTSIZE=%s\nHISTFILESIZE=%s\nHISTCONTROL=%s\nNOFILE=%s\nCDF=%s\nFF=%s\nFP=%s\n' "$PATH" "$EDITOR" "$VISUAL" "$PROJECTS" "$HISTFILE" "$HISTSIZE" "$HISTFILESIZE" "$HISTCONTROL" "$(ulimit -Sn)" "$(type -t cdf)" "$(type -t ff)" "$(type -t fp)" """
    modes = [
        ["/usr/bin/bash", "--noprofile", "--rcfile", "/root/.bashrc", "-i", "-c", probe],
        ["/usr/bin/bash", "-l", "-i", "-c", probe],
    ]
    for command in modes:
        cp = subprocess.run(
            command, check=False, text=True, capture_output=True, timeout=20,
            env={"HOME": "/root", "USER": "root", "PATH": "/usr/bin:/bin"},
        )
        assert cp.returncode == 0, cp.stderr or cp.stdout
        values = dict(line.split("=", 1) for line in cp.stdout.splitlines() if "=" in line)
        assert values["PATH"] == expected_path
        assert values["EDITOR"] == "vim"
        assert values["VISUAL"] == "vim"
        assert values["PROJECTS"] == "/root/projects"
        assert values["HISTFILE"] == "/dev/null"
        assert values["HISTSIZE"] == "500"
        assert values["HISTFILESIZE"] == "0"
        assert values["HISTCONTROL"] == "ignoreboth:erasedups"
        assert int(values["NOFILE"]) >= 65536
        assert values["CDF"] == values["FF"] == values["FP"] == "function"


@pytest.mark.workstation_host
def test_home_manager_relocation_preserves_native_policy() -> None:
    flake = pathlib.Path(__file__).resolve().parents[1] / "workstation/nix"
    expression = f"""
      let
        f = builtins.getFlake {json.dumps("path:" + str(flake))};
        pkgs = import f.inputs.nixpkgs {{ system = "x86_64-linux"; }};
        h = f.inputs.home-manager.lib.homeManagerConfiguration {{
          inherit pkgs;
          modules = [
            {{
              home.username = "relocated";
              home.homeDirectory = "/home/relocated";
              xdg.dataHome = "/srv/relocated-data";
              xdg.configHome = "/srv/relocated-config";
            }}
            (builtins.toPath {json.dumps(str(flake / "nix/home.nix"))})
          ];
        }};
      in {{
        path = h.config.programs.bash.sessionVariables.PATH;
        projects = h.config.programs.bash.sessionVariables.PROJECTS;
        starship = h.config.programs.bash.sessionVariables.STARSHIP_CONFIG;
        mise = h.config.xdg.configFile."mise/config.toml".text;
        bash = h.config.programs.bash.bashrcExtra;
      }}
    """
    projected = json.loads(subprocess.check_output(
        ["/usr/bin/nix", "--extra-experimental-features", "nix-command flakes",
         "eval", "--offline", "--no-write-lock-file", "--impure", "--json",
         "--expr", expression], text=True, timeout=60,
    ))
    assert projected["path"].split(":")[:3] == [
        "/srv/relocated-data/mise/shims", "/home/relocated/tools/bin",
        "/home/relocated/.cargo/bin",
    ]
    assert projected["projects"] == "/home/relocated/projects"
    assert projected["starship"] == "/srv/relocated-config/starship.toml"
    assert projected["path"] in projected["bash"]
    assert tomllib.loads(projected["mise"])["settings"]["trusted_config_paths"] == [
        "/home/relocated/projects/ordivon/domains/game",
        "/home/relocated/projects/ordivon/capabilities/media",
    ]


@pytest.mark.workstation_host
def test_default_workstation_owned_observability_services_remain_cold() -> None:
    for service in (
        "netdata.service",
        "prometheus.service",
        "ordivon-gatus.service",
    ):
        active = subprocess.run(
            ["/usr/bin/systemctl", "is-active", service],
            text=True, capture_output=True, timeout=10,
        )
        enabled = subprocess.run(
            ["/usr/bin/systemctl", "is-enabled", service],
            text=True, capture_output=True, timeout=10,
        )
        assert active.stdout.strip() == "inactive", (service, active.stdout, active.stderr)
        assert enabled.stdout.strip() == "disabled", (service, enabled.stdout, enabled.stderr)

    netdata_socket = subprocess.run(
        ["/usr/bin/ss", "-ltnH", "sport", "=", ":19999"],
        text=True, capture_output=True, timeout=10,
    )
    assert netdata_socket.returncode == 0, netdata_socket.stderr
    assert not netdata_socket.stdout.strip(), netdata_socket.stdout

def _osquery(query: str) -> list[dict[str, str]]:
    import json
    cp = subprocess.run(["/usr/bin/osqueryi", "--json", query], text=True, capture_output=True, timeout=20)
    assert cp.returncode == 0, cp.stderr or cp.stdout
    rows = json.loads(cp.stdout)
    assert rows
    return rows


@pytest.mark.workstation_host
def test_osquery_is_generic_host_inventory_authority() -> None:
    root = pathlib.Path(__file__).resolve().parents[1] / "inventory" / "queries"
    system = _osquery((root / "system_identity.sql").read_text().strip())[0]
    operating_system = _osquery((root / "os_version.sql").read_text().strip())[0]
    uptime = _osquery((root / "uptime.sql").read_text().strip())[0]
    assert system["hostname"]
    assert int(system["physical_memory"]) > 0
    assert operating_system["platform"] == "arch"
    assert int(uptime["total_seconds"]) >= 0


@pytest.mark.workstation_host
def test_handoff_enforces_opentofu_compatibility(tmp_path: pathlib.Path) -> None:
    """Use the controller's CLI and filesystem mirror without a backend or credentials."""
    root = _REPO / "platform/workstation/tofu/agent-birth-handoff"
    for source in (*root.glob("*.tf"), root / ".terraform.lock.hcl"):
        (tmp_path / source.name).write_bytes(source.read_bytes())

    def tofu(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/usr/bin/tofu", *args],
            cwd=tmp_path,
            env={
                "HOME": str(tmp_path),
                "PATH": "/usr/bin",
                "CHECKPOINT_DISABLE": "1",
                "TF_CLI_CONFIG_FILE": str(root / "tofurc"),
            },
            text=True, capture_output=True, timeout=30,
        )

    init = tofu("init", "-backend=false", "-input=false", "-lockfile=readonly", "-no-color")
    assert init.returncode == 0, init.stderr
    valid = tofu("validate", "-json")
    assert valid.returncode == 0, valid.stdout or valid.stderr

    # Changing the CLI constraint alone must break this otherwise valid root.
    versions = tmp_path / "versions.tf"
    incompatible, changed = re.subn(
        r'(\b(?:opentofu|required_version)\s*=\s*")=[^"]+"', r'\g<1>= 99.0.0"', versions.read_text()
    )
    assert changed == 1
    versions.write_text(incompatible)
    invalid = tofu("validate", "-json")
    assert invalid.returncode == 1, invalid.stdout or invalid.stderr
    assert any(
        item["severity"] == "error"
        and item["range"]["filename"] == versions.name
        and item["snippet"]["context"] == "language"
        and "99.0.0" in item["snippet"]["code"]
        for item in json.loads(invalid.stdout)["diagnostics"]
    ), invalid.stdout
