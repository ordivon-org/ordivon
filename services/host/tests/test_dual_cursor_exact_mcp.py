"""Direct Store callers retain their own typed cursor boundary.

Native MCP coercion and advertised bounds are covered by the independent
11-operation SDK boundary matrix in test_numeric_wire_refinement.py.
"""

import pytest

from ordivon_host_v2.attention_store import AttentionStore


@pytest.mark.parametrize("cursor", [True, False, 1.0, 0.0, "1", "0", -1])
def test_direct_attention_ack_rejects_non_exact_or_negative_cursor(cursor: object) -> None:
    store = AttentionStore("postgresql://unused.invalid/host")
    with pytest.raises(ValueError, match="exact integer"):
        store.ack("actor:cursor", cursor=cursor, client_request_id="ack:invalid")
