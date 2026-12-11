"""Provider-attested API-key capability facts for the Finance observer lane.

A successful signed GET proves that a key can read. It does not prove what else
the key may do, so a read-only claim inferred from a successful call is not a
capability attestation. The venue is the authority: Binance exposes the grant set
at ``GET /sapi/v1/account/apiRestrictions`` (official Wallet SDK
``get_api_key_permission``). This is the same pattern as OAuth 2.0 token
introspection (RFC 7662) and IAM policy simulation: ask the authority for the
principal's effective grants instead of inferring them from observed behaviour.

The Finance lane keeps two credentials with disjoint powers (least privilege and
separation of duties, NIST SP 800-53 AC-5/AC-6):

  observer  read-attested and unable to move funds
  executor  read-attested, order-capable and unable to move funds

A key that carries both a trading grant and a fund-moving grant is neither role.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from ordivon_capital.binance_sdk import dump_sdk_model

OBSERVER_READ_ONLY = "OBSERVER_READ_ONLY"
EXECUTOR_ORDER_CAPABLE = "EXECUTOR_ORDER_CAPABLE"
MIXED_NON_COMPLIANT = "MIXED_NON_COMPLIANT"
INSUFFICIENT_READ = "INSUFFICIENT_READ"
UNATTESTED = "UNATTESTED"

ATTESTED = "ATTESTED"
ATTESTATION_UNAVAILABLE = "ATTESTATION_UNAVAILABLE"

TRADING_GRANTS = (
    "enableSpotAndMarginTrading",
    "enableFutures",
    "enableMargin",
    "enablePortfolioMarginTrading",
    "enableVanillaOptions",
    "enableFixApiTrade",
)
FUND_GRANTS = (
    "enableWithdrawals",
    "permitsUniversalTransfer",
    "enableInternalTransfer",
)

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


class BinanceKeyPermissionError(RuntimeError):
    """The provider could not attest the bound key's grants."""


# Declared by config/network_v2_public_data.json#authorities.binanceWalletRest.
# The SAPI account endpoint is api.binance.com, not the USD-M fapi host, so it
# must use the wallet egress route rather than the USD-M one.
WALLET_PROXY_PORT = 19290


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


def trading_capable(observed: dict[str, bool]) -> bool:
    return any(observed.get(name) is True for name in TRADING_GRANTS)


def fund_safe(observed: dict[str, bool]) -> bool:
    return not any(observed.get(name) is True for name in FUND_GRANTS)


def classify(observed: dict[str, bool]) -> str:
    """Derive the credential class; never accept a caller-asserted class."""
    if observed.get("enableReading") is not True:
        return INSUFFICIENT_READ
    if not fund_safe(observed):
        return MIXED_NON_COMPLIANT
    if trading_capable(observed):
        return EXECUTOR_ORDER_CAPABLE
    return OBSERVER_READ_ONLY


def attest(payload: Any, *, fingerprint: str | None = None) -> dict[str, Any]:
    observed = observed_grants(payload)
    return {
        "provider": "BINANCE",
        "method": "get_api_key_permission",
        "source": "BINANCE_SAPI_GET_API_RESTRICTIONS",
        "standing": ATTESTED,
        "observed": observed,
        "class": classify(observed),
        "readAttested": observed.get("enableReading") is True,
        "tradingCapable": trading_capable(observed),
        "fundSafe": fund_safe(observed),
        # Binance exposes no separate "futures read-only" grant. A USD-M reader
        # therefore carries enableFutures; execution still needs a distinct,
        # separately attested executor key. Record the blind spot instead of
        # silently treating the grant as absent.
        "unresolvedGrants": ["enableFutures"] if observed.get("enableFutures") is True else [],
        "fingerprint": fingerprint,
    }


def unavailable(*, reason: str) -> dict[str, Any]:
    """Fail-closed capability record; never a silent upgrade to read-only."""
    return {
        "provider": "BINANCE",
        "method": "get_api_key_permission",
        "source": "BINANCE_SAPI_GET_API_RESTRICTIONS",
        "standing": ATTESTATION_UNAVAILABLE,
        "reason": reason,
        "observed": {},
        "class": UNATTESTED,
        "readAttested": False,
        "tradingCapable": False,
        "fundSafe": False,
        "unresolvedGrants": [],
        "fingerprint": None,
    }


_FINGERPRINT_SALT = b"ordivon.capital.binance.key-identity.v1"
_FINGERPRINT_ROUNDS = 100_000


def key_fingerprint(api_key: str) -> str:
    """Stable, non-reversible key identity so two roles cannot share one key unnoticed.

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


def permission_facts(permission: dict[str, Any]) -> dict[str, Any]:
    """Read one attested role fact without trusting caller-supplied class names."""
    observed = permission.get("observed") if isinstance(permission, dict) else None
    if not isinstance(observed, dict):
        return {
            "attested": False,
            "class": UNATTESTED,
            "readAttested": False,
            "tradingCapable": False,
            "fundSafe": False,
            "fingerprint": None,
            "observed": {},
        }
    derived = classify(observed)
    return {
        "attested": permission.get("standing") == ATTESTED,
        "class": derived,
        "readAttested": observed.get("enableReading") is True,
        "tradingCapable": trading_capable(observed),
        "fundSafe": fund_safe(observed),
        "fingerprint": permission.get("fingerprint"),
        "observed": observed,
    }


def probe_or_unavailable(
    credential_dir: Path,
    *,
    proxy_host: str = "127.0.0.1",
    proxy_port: int = WALLET_PROXY_PORT,
) -> dict[str, Any]:
    """Capability attestation is an adjunct: it must never suppress the read snapshot.

    Every failure is recorded as ATTESTATION_UNAVAILABLE, which is treated as
    "cannot prove the grant set" by every consumer (fail closed), never as safe.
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

