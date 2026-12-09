"""Metadata projection laws through the existing Data property-test lane."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from hypothesis import given, settings
from hypothesis import strategies as st

PACKAGE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE / "src"))

from ordivon_data.catalog import inspect_catalog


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
