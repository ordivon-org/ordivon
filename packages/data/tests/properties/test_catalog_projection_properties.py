"""Metadata projection laws through the existing Data property-test lane."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

PACKAGE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE / "src"))

from ordivon_data.catalog import inspect_catalog
from ordivon_data.odps_projection import project_catalog, project_odps


@given(
    st.lists(
        st.tuples(st.integers(0, 4), st.integers(0, 4)),
        min_size=1, max_size=8, unique=True,
    ),
    st.data(),
)
@settings(max_examples=120, derandomize=True, database=None, deadline=None)
def test_metadata_projection_preserves_order_and_version_identity(identities, data):
    datasets = []
    expected = []
    for product, version in identities:
        ports = data.draw(st.lists(st.integers(0, 12), max_size=6, unique=True))
        port_ids = [f"urn:port:{port}" for port in ports]
        product_id, revision = f"product-{product}", f"v{version}"
        datasets.append({
            "@type": "dcat:Dataset",
            "dct:identifier": product_id,
            "dcat:version": revision,
            "dcat:distribution": [{"@id": port} for port in port_ids],
        })
        expected.append((product_id, revision, port_ids))

    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "catalog.json"
        for source, oracle in ((datasets, expected), (datasets[::-1], expected[::-1])):
            path.write_text(json.dumps({"@type": "dcat:Catalog", "dcat:dataset": source}))
            products = inspect_catalog(path)["products"]
            assert [
                (p["id"], p["version"], [d["id"] for d in p["distributions"]])
                for p in products
            ] == oracle
            assert all(
                d["verification"] == "NOT_CHECKED"
                for p in products for d in p["distributions"]
            )


@given(
    st.lists(
        st.tuples(st.integers(0, 8), st.integers(0, 8)),
        min_size=2, max_size=8, unique=True,
    ),
    st.data(),
)
@settings(max_examples=100, derandomize=True, database=None, deadline=None)
def test_owner_projection_composes_and_is_invariant_under_source_permutation(identities, data):
    sources = []
    expected = []
    for product, version in identities:
        ports = data.draw(st.lists(st.integers(0, 12), min_size=1, max_size=5, unique=True))
        product_id, revision = f"product-{product}", f"v{version}"
        names = [f"port-{port}" for port in ports]
        sources.append(json.dumps({
            "apiVersion": "v1.1.0", "kind": "DataProduct", "status": "active",
            "id": product_id, "version": revision, "name": product_id,
            "outputPorts": [{"name": name} for name in names],
        }).encode())
        expected.append((product_id, revision, names))
    permuted = list(data.draw(st.permutations(sources)))
    cut = data.draw(st.integers(1, len(sources) - 1))
    whole = project_catalog(sources)
    assert project_catalog(permuted) == whole

    def observe(catalog):
        return [
            (p["dct:identifier"], p["dcat:version"],
             [port["dct:title"] for port in p["dcat:distribution"]])
            for p in catalog["dcat:dataset"]
        ]

    left, right = project_catalog(permuted[:cut]), project_catalog(permuted[cut:])
    assert observe(whole) == sorted(expected)
    assert observe(whole) == sorted(observe(left) + observe(right))
    assert whole["dct:source"] == sorted(
        [{"@id": "urn:sha256:" + hashlib.sha256(raw).hexdigest()} for raw in sources],
        key=lambda source: source["@id"],
    )
    assert whole["dct:source"] == sorted(
        left["dct:source"] + right["dct:source"], key=lambda source: source["@id"]
    )

    # Semantic projection is unchanged by whitespace, but byte evidence is not.
    raw = sources[0]
    rendered = json.dumps(json.loads(raw), indent=2).encode()
    original, digest = project_odps(raw)
    reformatted, reformatted_digest = project_odps(rendered)
    assert original == reformatted
    assert digest != reformatted_digest


def _product(identity: str, version: str, ports: list[dict[str, str]]) -> bytes:
    return json.dumps({
        "apiVersion": "v1.1.0", "kind": "DataProduct", "status": "active",
        "id": identity, "version": version, "name": "product",
        "outputPorts": ports,
    }).encode()


def _uuid_spellings(value: UUID) -> tuple[str, ...]:
    return (str(value), str(value).upper(), value.hex, "{" + str(value) + "}", value.urn)


@given(st.uuids(), st.uuids(), st.booleans(), st.booleans())
@settings(max_examples=100, derandomize=True, database=None, deadline=None)
def test_product_version_identity_quotient(
    first: UUID, other: UUID, same_identity: bool, same_version: bool
) -> None:
    second = first if same_identity else other
    revision = "v1" if same_version else "v2"
    ports = [{"name": "output"}]
    left = _product(str(first), "v1", ports)
    assert project_catalog([left])["dcat:dataset"][0]["@id"] == first.urn
    for spelling in _uuid_spellings(second):
        right = _product(spelling, revision, ports)
        assert project_catalog([right])["dcat:dataset"][0]["@id"] == second.urn
        for sources in ([left, right], [right, left]):
            if first == second and revision == "v1":
                with pytest.raises(ValueError):
                    project_catalog(sources)
            else:
                datasets = project_catalog(sources)["dcat:dataset"]
                assert sorted((d["dct:identifier"], d["dcat:version"]) for d in datasets) == sorted(
                    [(str(first), "v1"), (spelling, revision)]
                )


@given(st.uuids(), st.uuids(), st.booleans(), st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=16))
@settings(max_examples=100, derandomize=True, database=None, deadline=None)
def test_port_identity_quotient_and_opaque_spelling(
    first: UUID, other: UUID, same_identity: bool, opaque_suffix: str
) -> None:
    second = first if same_identity else other

    def ports_for(a: str, b: str) -> list[dict[str, str]]:
        return [{"name": "first", "id": a}, {"name": "second", "id": b}]

    for spelling in _uuid_spellings(second):
        pair = ports_for(str(first), spelling)
        for ports in (pair, pair[::-1]):
            for port, identity in zip(ports, (first, second) if ports is pair else (second, first), strict=True):
                only, _ = project_odps(_product("product", "v1", [port]))
                assert only["dcat:distribution"][0]["@id"] == identity.urn
            if first == second:
                with pytest.raises(ValueError):
                    project_odps(_product("product", "v1", ports))
            else:
                dataset, _ = project_odps(_product("product", "v1", ports))
                assert {p["@id"] for p in dataset["dcat:distribution"]} == {first.urn, second.urn}

    opaque = "port-" + opaque_suffix
    pair = ports_for(opaque, opaque.upper())
    for ports in (pair, pair[::-1]):
        dataset, _ = project_odps(_product("product", "v1", ports))
        assert {p["dct:identifier"] for p in dataset["dcat:distribution"]} == {opaque, opaque.upper()}
