"""Isolated service-boundary controls; no live credentials, network, orders, or service changes."""

import json

from ordivon_capital.trading.binance_observer_service import (
    AUTH_KIND,
    METHOD,
    admit_observer_request,
    project_observer_result,
)


def _grant():
    return {
        "kind": AUTH_KIND,
        "requestId": "a" * 32,
        "peerUid": 50001,
        "purpose": METHOD,
        "validFrom": 100,
        "validUntil": 190,
        "carrierGeneration": "b" * 32,
        "workerRelease": "sha256:" + "c" * 64,
    }


def test_bound_operation_and_finite_independent_denials():
    g = _grant()
    req = json.dumps({"requestId": g["requestId"]}).encode()
    good = dict(
        peer_uid=g["peerUid"],
        now=110,
        credential_generation=g["carrierGeneration"],
        worker_release=g["workerRelease"],
    )
    assert admit_observer_request(req, g, **good) is None
    for different in (
        dict(peer_uid=0),
        dict(peer_uid=50002),
        dict(now=99),
        dict(now=190),
        dict(credential_generation="d" * 32),
        dict(worker_release="sha256:" + "0" * 64),
    ):
        assert admit_observer_request(req, g, **(good | different)) is not None
    for body in (
        b"{}",
        req[:-1] + b',"method":"other"}',
        req[:-1] + b',"url":"unused"}',
        b'{"requestId":"a","requestId":"b"}',
        b"[]",
        b"x" * 129,
    ):
        assert admit_observer_request(body, g, **good) is not None
    for changed in (
        g | {"purpose": "other"},
        g | {"validUntil": 1000},
        None,
        g | {"requestId": "e" * 32},
        g | {"validUntil": True},
    ):
        assert admit_observer_request(req, changed, **good) is not None


def test_project_only_qualified_minimal_output():
    result = {
        "method": METHOD,
        "standing": "SIGNED_READ_CONFIRMED",
        "externalFinancialWriteAttempted": False,
    }
    wire = json.dumps(result).encode()
    assert project_observer_result(0, wire) == result
    for rc, body in (
        (3, wire),
        (0, json.dumps(result | {"balance": "sentinel"}).encode()),
        (0, json.dumps(result | {"externalFinancialWriteAttempted": True}).encode()),
        (0, b'{"standing":"unknown"}'),
        (0, b"x" * 513),
    ):
        assert project_observer_result(rc, body)["standing"] == "OBSERVER_RESPONSE_UNQUALIFIED"
