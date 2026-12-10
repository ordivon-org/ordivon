from __future__ import annotations

import json
import string
from enum import Enum
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator

SCHEMAS = Path(__file__).parents[1] / "src" / "ordivon_composition" / "schemas"
HEX = "0123456789abcdef"
ALNUM = string.ascii_letters + string.digits
BREAKS = ("", "\n", "\r", "\r\n", "\u2028", "\u2029")


class Grammar(Enum):
    DIGEST = "sha256"
    IDENTIFIER = "identifier"
    EVIDENCE = "evidence"
    INTERFACE = "interface-compatibility:sha256"

    def accepts(self, token: object) -> bool:
        if not isinstance(token, str) or not token:
            return False
        if self is Grammar.IDENTIFIER:
            return token[0] in ALNUM and all(c in ALNUM + "._:/-" for c in token)
        if self is Grammar.EVIDENCE:
            return not any(c.isspace() for c in token)
        prefix = self.value + ":"
        return (
            token.startswith(prefix)
            and len(token) == len(prefix) + 64
            and all(c in HEX for c in token[len(prefix) :])
        )


def token_contracts() -> dict[Grammar, list[tuple[str, Draft202012Validator]]]:
    contracts = {kind: [] for kind in Grammar}
    for path in sorted(SCHEMAS.glob("*.schema.json")):
        schema = json.loads(path.read_text())
        for kind in (Grammar.DIGEST, Grammar.IDENTIFIER):
            if kind.value in schema.get("$defs", {}):
                contracts[kind].append(
                    (path.name, Draft202012Validator(schema["$defs"][kind.value]))
                )
    gate = json.loads((SCHEMAS / "composition-gate-result-v1.schema.json").read_text())
    interface = json.loads((SCHEMAS / "interface-compatibility-result-v1.schema.json").read_text())
    contracts[Grammar.EVIDENCE].append(
        ("gate:evidence", Draft202012Validator(gate["properties"]["evidenceRefs"]["items"]))
    )
    contracts[Grammar.DIGEST].append(
        ("gate:digest", Draft202012Validator(gate["properties"]["manifestDigest"]))
    )
    contracts[Grammar.INTERFACE].append(
        ("interface:evidence", Draft202012Validator(interface["properties"]["evidenceRef"]))
    )
    return contracts


CONTRACTS = token_contracts()
SEEDS = {
    Grammar.DIGEST: "sha256:" + "0" * 64,
    Grammar.IDENTIFIER: "gate:valid",
    Grammar.EVIDENCE: "evidence:valid",
    Grammar.INTERFACE: "interface-compatibility:sha256:" + "0" * 64,
}


def tokens(kind: Grammar):
    if kind is Grammar.IDENTIFIER:
        return st.tuples(
            st.sampled_from(tuple(ALNUM)),
            st.text(alphabet=ALNUM + "._:/-", max_size=80),
        ).map("".join)
    if kind is Grammar.EVIDENCE:
        return st.text(
            alphabet=st.characters().filter(lambda c: not c.isspace()), min_size=1, max_size=80
        )
    return st.text(alphabet=HEX, min_size=64, max_size=64).map(
        lambda value: kind.value + ":" + value
    )


@pytest.mark.parametrize("kind", list(Grammar))
@settings(max_examples=100, derandomize=True, database=None, deadline=None)
@given(data=st.data())
def test_schema_token_language_matches_independent_grammar(kind: Grammar, data) -> None:
    valid = data.draw(tokens(kind))
    arbitrary = data.draw(st.one_of(st.text(max_size=120), st.none(), st.integers(), st.booleans()))
    assert kind.accepts(valid)
    samples = [arbitrary, valid, valid[:-1], valid + "a", " " + valid, "", None]
    samples.extend(seed + suffix for seed in (SEEDS[kind], valid) for suffix in BREAKS)
    positions = {0, len(valid) - 1, data.draw(st.integers(0, len(valid) - 1))}
    samples.extend(
        valid[:position] + replacement + valid[position + 1 :]
        for position in positions
        for replacement in ("A", "a", "0", "_", " ", "é")
    )
    assert CONTRACTS[kind]
    for label, validator in CONTRACTS[kind]:
        for sample in samples:
            assert validator.is_valid(sample) is kind.accepts(sample), (label, sample)
