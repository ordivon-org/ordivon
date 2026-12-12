"""Provider grant-set attestation for one API key. Facts only.

A successful signed GET proves that a key can read. It does not prove what else the
key may do, so a read-only claim inferred from a successful call is not a capability
attestation. The venue is the authority: Binance exposes the grant set at
``GET /sapi/v1/account/apiRestrictions`` (official Wallet SDK
``get_api_key_permission``), the same pattern as OAuth 2.0 token introspection
(RFC 7662) or IAM policy simulation.

This module captures and records the grant set. It does not classify roles, decide
fund safety, or compare keys: a role name is not a fact and a number is not a fact.
``trading/credential_authority.py`` projects the three facts a reader needs, and
every policy or trading limit lives outside both modules.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ordivon_capital.binance_sdk import dump_sdk_model

from .credential_authority import ATTESTATION_UNAVAILABLE, ATTESTED


class BinanceKeyPermissionError(RuntimeError):
    """The provider could not attest the bound key's grants."""


# Declared by config/network_v2_public_data.json#authorities.binanceWalletRest.
# The SAPI account endpoint is api.binance.com, not the USD-M fapi host, so it
# must use the wallet egress route rather than the USD-M one.
WALLET_PROXY_PORT = 19290

_SDK_FIELDS = {
    "enable_reading": "enableReading",
    "enable_spot_and_margin_trading": "enableSpotAndMarginTrading",
    "enable_withdrawals": "enableWithdrawals",
    "enable_futures": "enableFutures",
    "enable_fix_api_trade": "enableFixApiTrade",
    "enable_fix_read_only": "enableFixReadOnly",
    "enable_margin": "enableMargin",
    "enable_portfolio_margin_trading": "enablePortfolioMarginTrading",
    "enable_vanilla_options": "enableVanillaOptions",
    "enable_internal_transfer": "enableInternalTransfer",
    "permits_universal_transfer": "permitsUniversalTransfer",
    "ip_restrict": "ipRestrict",
}


def observed_grants(payload: Any) -> dict[str, bool]:
    """Project provider key-permission fields into one boolean vocabulary."""
    data = dump_sdk_model(payload)
    if not isinstance(data, dict):
        raise BinanceKeyPermissionError("key-permission payload must be an object")
    observed: dict[str, bool] = {}
    for field, name in _SDK_FIELDS.items():
        value = data.get(field, data.get(name))
        if type(value) is bool:
            observed[name] = value
    if "enableReading" not in observed:
        raise BinanceKeyPermissionError("key-permission payload lacks enableReading")
    return observed


def attest(payload: Any, *, fingerprint: str | None = None) -> dict[str, Any]:
    """Record the attested grant set. No interpretation, no class, no verdict."""
    observed = observed_grants(payload)
    return {
        "provider": "BINANCE",
        "method": "get_api_key_permission",
        "source": "BINANCE_SAPI_GET_API_RESTRICTIONS",
        "standing": ATTESTED,
        "observed": observed,
        "readAttested": observed.get("enableReading") is True,
        "fingerprint": fingerprint,
    }


def unavailable(*, reason: str) -> dict[str, Any]:
    """Fail-closed record: no attestation means no fact, never a silent upgrade."""
    return {
        "provider": "BINANCE",
        "method": "get_api_key_permission",
        "source": "BINANCE_SAPI_GET_API_RESTRICTIONS",
        "standing": ATTESTATION_UNAVAILABLE,
        "reason": reason,
        "observed": {},
        "readAttested": False,
        "fingerprint": None,
    }


_FINGERPRINT_SALT = b"ordivon.capital.binance.key-identity.v1"
_FINGERPRINT_ROUNDS = 100_000


def key_fingerprint(api_key: str) -> str:
    """Stable, non-reversible key identity.

    A salted key-derivation (PBKDF2-HMAC-SHA256) rather than a bare digest: the
    fingerprint only needs deterministic equality across processes, but if it ever
    leaks it must not permit cheap offline recovery of the key.
    """
    digest = hashlib.pbkdf2_hmac(
        "sha256", api_key.encode(), _FINGERPRINT_SALT, _FINGERPRINT_ROUNDS
    )
    return "pbkdf2-sha256:" + digest.hex()[:16]


def probe_key_permission(
    credential_dir: Path,
    *,
    proxy_host: str = "127.0.0.1",
    proxy_port: int = WALLET_PROXY_PORT,
    retries: int = 0,
) -> dict[str, Any]:
    """Ask the venue what the bound key may do. Emits grants, never key bytes."""
    api_key_path = credential_dir / "api_key"
    private_key_path = credential_dir / "private.pem"
    secret_path = credential_dir / "secret"
    if not api_key_path.is_file():
        raise BinanceKeyPermissionError("bound api_key file is missing")
    api_key = api_key_path.read_text().strip()
    if not api_key:
        raise BinanceKeyPermissionError("bound api_key file is empty")
    private_key = private_key_path.read_bytes() if private_key_path.is_file() else None
    secret = secret_path.read_text().strip() if secret_path.is_file() else None
    if not private_key and not secret:
        raise BinanceKeyPermissionError("bound key material is missing")

    from binance_common.configuration import ConfigurationRestAPI
    from binance_sdk_wallet.wallet import Wallet

    rest = Wallet(
        config_rest_api=ConfigurationRestAPI(
            api_key=api_key,
            api_secret=secret,
            private_key=private_key,
            timeout=10_000,
            retries=retries,
            proxy={"protocol": "http", "host": proxy_host, "port": proxy_port},
        )
    ).rest_api
    response = rest.get_api_key_permission(recv_window=5000)
    if response.status != 200:
        raise BinanceKeyPermissionError(f"key-permission status {response.status}")
    return attest(response.data(), fingerprint=key_fingerprint(api_key))


def probe_or_unavailable(
    credential_dir: Path,
    *,
    proxy_host: str = "127.0.0.1",
    proxy_port: int = WALLET_PROXY_PORT,
) -> dict[str, Any]:
    """Attestation is an adjunct: it must never suppress the read snapshot.

    Every failure is recorded as ATTESTATION_UNAVAILABLE, which every consumer
    treats as "cannot prove the grant set", never as safe.
    """
    try:
        return probe_key_permission(
            credential_dir, proxy_host=proxy_host, proxy_port=proxy_port
        )
    except BinanceKeyPermissionError as exc:
        return unavailable(reason=type(exc).__name__)
    except ImportError:
        return unavailable(reason="OFFICIAL_WALLET_SDK_UNAVAILABLE")
    except Exception as exc:  # provider SDK error types are not stable API surface
        return unavailable(reason=type(exc).__name__)
