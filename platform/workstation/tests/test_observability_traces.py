from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_tempo_is_digest_pinned_private_and_profile_owned() -> None:
    import yaml

    quadlet = (ROOT / "tempo/ordivon-tempo.container").read_text(encoding="utf-8")
    image_lines = re.findall(r"^Image=(.+)$", quadlet, re.MULTILINE)
    assert len(image_lines) == 1
    image, = image_lines
    assert re.fullmatch(r"docker\.io/grafana/tempo@sha256:[0-9a-f]{64}", image)
    play = yaml.safe_load((ROOT / "ansible/observability-traces.yml").read_text())[0]
    assert play["vars"]["tempo_image"] == image
    assert "Network=host" in quadlet
    assert "User=10001" in quadlet
    assert "Group=10001" in quadlet
    assert "PartOf=ordivon-observability-heavy.target" in quadlet
    assert "Pull=never" in quadlet
    assert "NoNewPrivileges=true" in quadlet
    assert "DropCapability=all" in quadlet
    assert "StopTimeout=60" in quadlet
    assert "TimeoutStopSec=75" in quadlet


def _assert_trace_configuration(tempo: dict, vector: dict, grafana: dict) -> None:
    server = tempo["server"]
    assert server["http_listen_address"] == "127.0.0.1"
    assert server["http_listen_port"] == 3200
    otlp = tempo["distributor"]["receivers"]["otlp"]["protocols"]
    assert otlp["grpc"]["endpoint"] == "127.0.0.1:14317"
    assert otlp["http"]["endpoint"] == "127.0.0.1:14318"
    storage = tempo["storage"]["trace"]
    assert storage["backend"] == "local"
    assert storage["wal"]["path"] == "/var/tempo/wal"
    assert storage["local"]["path"] == "/var/tempo/blocks"
    assert tempo["usage_report"]["reporting_enabled"] is False

    def scalar_values(value):
        if isinstance(value, dict):
            for key, child in value.items():
                yield key
                yield from scalar_values(child)
        elif isinstance(value, list):
            for child in value:
                yield from scalar_values(child)
        else:
            yield value

    assert not any(isinstance(v, str) and "kafka" in v.lower() for v in scalar_values(tempo))
    assert vector["sources"]["otel"]["use_otlp_decoding"]["traces"] is True
    sinks = vector["sinks"]
    assert "otel_traces_deferred" not in sinks
    assert all(sink["type"] != "blackhole" for sink in sinks.values())
    trace_sinks = {name for name, sink in sinks.items() if "otel.traces" in sink["inputs"]}
    assert trace_sinks == {"otel_traces_tempo"}
    trace = sinks["otel_traces_tempo"]
    assert trace["inputs"] == ["otel.traces"]
    assert trace["type"] == "opentelemetry"
    protocol = trace["protocol"]
    assert protocol["type"] == "http"
    assert protocol["method"] == "post"
    assert protocol["uri"] == f"http://{otlp['http']['endpoint']}/v1/traces"
    assert protocol["encoding"]["codec"] == "otlp"

    datasources = grafana["datasources"]
    matches = [
        row for row in datasources
        if row["name"] == "Tempo" or row["uid"] == "operations-tempo"
    ]
    assert len(matches) == 1
    datasource = matches[0]
    assert datasource["name"] == "Tempo"
    assert datasource["uid"] == "operations-tempo"
    assert datasource["type"] == "tempo"
    assert datasource["url"] == (
        f"http://{server['http_listen_address']}:{server['http_listen_port']}"
    )
    assert datasource["editable"] is False


def test_trace_configuration_is_semantic_and_representation_independent() -> None:
    import json

    import yaml

    paths = ("tempo.yaml", "vector.yaml", "grafana-datasources.yaml")
    original = tuple((ROOT / "observability" / p).read_text(encoding="utf-8") for p in paths)
    values = tuple(yaml.safe_load(text) for text in original)
    encodings = (
        original,
        tuple(yaml.safe_dump(v, sort_keys=True) for v in values),
        tuple(yaml.safe_dump(v, sort_keys=False, default_flow_style=True) for v in values),
        tuple(json.dumps(v) for v in values),
    )
    for documents in encodings:
        _assert_trace_configuration(*(yaml.safe_load(text) for text in documents))


def test_trace_playbook_keeps_tempo_cold_by_default_and_has_explicit_acceptance() -> None:
    import yaml
    from jinja2 import Environment, StrictUndefined

    play = yaml.safe_load(
        (ROOT / "ansible/observability-traces.yml").read_text(encoding="utf-8")
    )[0]
    flag = "ordivon_trace_observability_acceptance"
    assert play["vars"][flag] is False
    assert play["vars"]["tempo_image"]
    tasks = play["tasks"]
    admissions = [
        i for i, task in enumerate(tasks)
        if task.get("ansible.builtin.command", {}).get("argv")
        == ["/usr/bin/podman", "image", "exists", "{{ tempo_image }}"]
    ]
    assert len(admissions) == 1
    transitions = [
        (i, task, task["ansible.builtin.systemd_service"])
        for i, task in enumerate(tasks)
        if task.get("ansible.builtin.systemd_service", {}).get("name")
        == "ordivon-tempo.service"
    ]
    readiness = [
        (i, task) for i, task in enumerate(tasks)
        if task.get("ansible.builtin.uri", {}).get("url")
        == "http://127.0.0.1:3200/ready"
    ]
    assert len(transitions) == 2
    assert len(readiness) == 1
    env = Environment(undefined=StrictUndefined)
    # Only the two supported Boolean inputs are modeled here.
    env.filters["bool"] = bool

    def selected(task, acceptance):
        condition = task.get("when")
        return condition is None or bool(
            env.compile_expression(condition)(**{flag: acceptance})
        )

    for acceptance in (False, True):
        active = [(i, args) for i, task, args in transitions
                  if selected(task, acceptance)]
        assert len(active) == 1
        index, args = active[0]
        assert admissions[0] < index
        assert args["enabled"] is False
        assert args["state"] == ("started" if acceptance else "stopped")
        checks = [i for i, task in readiness if selected(task, acceptance)]
        if acceptance:
            assert len(checks) == 1 and index < checks[0]
        else:
            assert not checks


def test_heavy_profile_includes_tempo_without_boot_enablement() -> None:
    target = (ROOT / "systemd/ordivon-observability-heavy.target").read_text(encoding="utf-8")
    assert "ordivon-tempo.service" in target
    assert "WantedBy=multi-user.target" not in target
