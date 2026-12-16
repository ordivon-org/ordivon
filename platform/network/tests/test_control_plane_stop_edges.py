from pathlib import Path

import pytest
import z3

from formal import control_plane_independence as model


def _unit(tmp_path: Path, name: str, directives: str = "") -> Path:
    path = tmp_path / name
    path.write_text(f"[Unit]\n{directives}", encoding="utf-8")
    return path


def test_checked_in_callback_stop_is_supported_by_the_formal_gate():
    proof = model.proof()
    assert proof["standing"] == "PROVED_WITHIN_SOURCE_GRAPH"
    assert proof["explicitStopProof"] == "UNSAT: no management stop reaches Network v2"


def test_stop_propagated_from_is_directed_stop_only(tmp_path):
    owner, callback = "network-v2-owner.service", "network-v2-callback.socket"
    sources = {
        owner: _unit(tmp_path, owner),
        callback: _unit(tmp_path, callback, "StopPropagatedFrom=network-v2-owner-alias.service\n"),
    }
    coupling, stop = model.relationship_graphs(
        sources, {"network-v2-owner-alias.service": owner}
    )
    assert coupling == {owner: set(), callback: set()}
    assert stop == {owner: {callback}, callback: set()}
    assert model.symbolic_crossing(stop, {owner}, {callback}) == z3.sat
    assert model.symbolic_crossing(stop, {callback}, {owner}) == z3.unsat


def test_forbidden_management_stop_is_falsified_through_part_of(tmp_path):
    gateway = "ordivon-gateway.service"
    bridge, callback = "operator-bridge.service", "network-v2-callback.socket"
    coupling, stop = model.relationship_graphs(
        {
            gateway: _unit(tmp_path, gateway),
            bridge: _unit(tmp_path, bridge, f"PartOf={gateway}\n"),
            callback: _unit(tmp_path, callback, f"StopPropagatedFrom={bridge}\n"),
        },
        {},
    )
    assert model.symbolic_crossing(coupling, {gateway}, {callback}) == z3.unsat
    assert model.symbolic_crossing(stop, {gateway}, {callback}) == z3.sat
    assert model.concrete_path(stop, {gateway}, {callback}) == [gateway, bridge, callback]


@pytest.mark.parametrize("directive", ["Before=", "PropagatesStopTo=", "Conflicts="])
def test_other_reverse_or_mutual_directives_stay_unmodeled(tmp_path, directive):
    unit = "network-v2-callback.socket"
    source = _unit(tmp_path, unit, f"{directive}foreign.service\n")
    with pytest.raises(model.UnsupportedSource, match="unmodeled coupling directive"):
        model.relationship_graphs({unit: source}, {})


def test_stop_list_reset_requires_native_merge(tmp_path):
    unit = "network-v2-callback.socket"
    source = _unit(tmp_path, unit, "StopPropagatedFrom=\n")
    with pytest.raises(model.UnsupportedSource, match="reset StopPropagatedFrom"):
        model.relationship_graphs({unit: source}, {})
