"""Qualification transport only, never installed into the release. No external socket connect."""

import base64
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

import requests
from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa

from ordivon_capital.trading import binance_observer_service as b


def qualify(action, public_key, *, redirect=False):
    calls = []

    def audit(event, args):
        if event == "socket.connect":
            raise AssertionError("external network forbidden in qualification signer")

    sys.addaudithook(audit)

    def offline(adapter, prepared, **kwargs):
        u = urlsplit(prepared.url)
        assert (
            prepared.method == "GET"
            and u.hostname == "fapi.binance.com"
            and u.path == "/fapi/v1/accountConfig"
        )
        assert prepared.headers["X-MBX-APIKEY"] == "SYNTHETIC-NOT-A-BINANCE-KEY"
        unsigned, sep, _ = u.query.rpartition("&signature=")
        assert sep
        signature = dict(parse_qsl(u.query))["signature"]
        eddsa.new(public_key, "rfc8032").verify(unsigned.encode(), base64.b64decode(signature))
        calls.append(1)
        assert len(calls) == 1
        response = requests.Response()
        response.status_code = 302 if redirect else 200
        if redirect:
            response.headers["Location"] = "/fapi/v1/accountConfig"
        response.request = prepared
        response._content_consumed = True
        response.url = prepared.url
        response._content = b'{"canTrade":false,"feeTier":0,"ignored":"SYNTHETIC-STATUS-SENTINEL"}'
        response.headers["Content-Type"] = "application/json"
        return response

    with patch.object(requests.adapters.HTTPAdapter, "send", offline):
        rc = action()
    if redirect:
        assert rc != 0 and len(calls) == 1, "a 3xx must not trigger a second signed HTTP send"
    elif rc == 0:
        assert len(calls) == 1
    else:
        assert not calls
    return rc


def main():
    if sys.argv[1:] == ["--manager-fixture"]:
        # The disposable systemd manager binds only test credentials, and this *test-only* harness
        # replaces HTTP delivery. The production main/manager/peer checks and SDK signer are unchanged.
        return qualify(
            b.main, ECC.import_key(Path("/opt/qualification/synthetic.pub").read_bytes())
        )
    if len(sys.argv) != 1:
        return 2
    key = ECC.generate(curve="Ed25519")
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "api_key").write_text("SYNTHETIC-NOT-A-BINANCE-KEY")
        (root / "private.pem").write_text(key.export_key(format="PEM"))

        def sign():
            result = b._fixed_observer(root)
            assert result == b.receipt("SIGNED_READ_CONFIRMED")
            return 0

        assert qualify(sign, key.public_key()) == 0

        def refuse_redirect():
            result = b._fixed_observer(root)
            assert result["standing"] != "SIGNED_READ_CONFIRMED"
            return 3

        assert qualify(refuse_redirect, key.public_key(), redirect=True) == 3
    print(
        json.dumps(
            {
                "fixedProductionSignerUsed": True,
                "offlineSignatureVerified": True,
                "officialSignedGETsAgainstFixture": 1,
                "redirectControlFirstSends": 1,
                "redirectControlFollowups": 0,
                "networkConnectAttempts": 0,
                "realProviderCalls": 0,
                "uid": os.getuid(),
                "status": "QUALIFIED_OFFLINE_ONLY",
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
