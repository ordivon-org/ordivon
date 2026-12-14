from __future__ import annotations

from hypothesis import example, given, settings
from hypothesis import strategies as st

from artifact_capabilities.publication.geometry import evaluate_raster_geometry
from artifact_capabilities.publication.semantic_layout import (
    build_semantic_layout_graph,
    evaluate_semantic_layout_graph,
)

margin = st.integers(min_value=0, max_value=200)
page_spec = st.tuples(
    st.booleans(),
    st.one_of(st.none(), st.lists(margin, min_size=0, max_size=6)),
)


def manifest(specs):
    return {
        "kind": "publication-canonical-raster-manifest",
        "pages": [
            {"page": index, "blank": blank, "marginsPx": margins}
            for index, (blank, margins) in enumerate(specs, 1)
        ],
    }


@settings(max_examples=180, deadline=None, derandomize=True)
@given(specs=st.lists(page_spec, max_size=12), threshold=margin)
@example(specs=[(False, [40, 50, 40, 50]), (False, [30, 30, 30, 30])], threshold=25)
@example(specs=[(True, [100] * 4), (False, [10, 40, 40, 40])], threshold=25)
@example(specs=[(False, None), (False, [25] * 4)], threshold=25)
def test_geometry_classification_law(specs, threshold):
    result = evaluate_raster_geometry(manifest(specs), minimum_edge_clearance_px=threshold)
    valid = [
        (i, margins)
        for i, (blank, margins) in enumerate(specs, 1)
        if not blank and margins is not None and len(margins) == 4
    ]
    blank_ids = {i for i, (blank, _) in enumerate(specs, 1) if blank}
    uncertain_ids = {
        i
        for i, (blank, margins) in enumerate(specs, 1)
        if not blank and (margins is None or len(margins) != 4)
    }
    tight = {i: margins for i, margins in valid if any(m < threshold for m in margins)}
    expected = (
        {(i, "PAGE_NOT_BLANK", "BLOCKER") for i in blank_ids}
        | {(i, "PAGE_GEOMETRY_OBSERVED", "UNCERTAIN") for i in uncertain_ids}
        | {(i, "MINIMUM_EDGE_CLEARANCE", "MAJOR") for i in tight}
    )
    findings = result["findings"]
    assert len(findings) == len(expected)
    assert {(f["page"], f["predicate"], f["severity"]) for f in findings} == expected
    for finding in findings:
        i = finding["page"]
        if i in tight:
            assert finding["id"] == f"edge-clearance:{i}"
            assert finding["evidence"] == {
                "observedPx": min(tight[i]),
                "requiredPx": threshold,
                "marginsPx": tight[i],
            }
        elif i in blank_ids:
            assert finding["id"] == f"blank-page:{i}"
        else:
            assert finding["id"] == f"geometry-unobserved:{i}"
    assert result["pageCount"] == len(specs)
    assert result["minimumRequiredEdgeClearancePx"] == threshold
    assert result["minimumObservedEdgeClearancePx"] == min(
        (m for _, margins in valid for m in margins), default=None
    )
    assert result["standing"] == (
        "FAIL" if blank_ids or tight else "UNCERTAIN" if uncertain_ids else "PASS"
    )


@settings(max_examples=100, deadline=None, derandomize=True)
@given(specs=st.lists(page_spec, max_size=12), a=margin, b=margin)
def test_geometry_threshold_and_order_law(specs, a, b):
    low, high = sorted((a, b))
    data = manifest(specs)
    l = evaluate_raster_geometry(data, minimum_edge_clearance_px=low)
    h = evaluate_raster_geometry(data, minimum_edge_clearance_px=high)
    reversed_h = evaluate_raster_geometry(
        {**data, "pages": data["pages"][::-1]}, minimum_edge_clearance_px=high
    )
    assert {f["id"] for f in l["findings"]} <= {f["id"] for f in h["findings"]}
    assert l["minimumObservedEdgeClearancePx"] == h["minimumObservedEdgeClearancePx"]
    assert {**h, "findings": sorted(h["findings"], key=lambda f: f["id"])} == {
        **reversed_h,
        "findings": sorted(reversed_h["findings"], key=lambda f: f["id"]),
    }


caption_ids = st.lists(st.integers(min_value=0, max_value=6).map(str), max_size=12)


@settings(max_examples=180, deadline=None, derandomize=True)
@given(figures=caption_ids, tables=caption_ids)
@example(figures=["1", "1"], tables=[])
@example(figures=["1"], tables=["1"])
def test_caption_identity_quotient_law(figures, tables):
    def rows(ids):
        return [
            {"id": value, "page": 1, "line": 10 * i, "captionLine": f"Caption {i}"}
            for i, value in enumerate(ids, 1)
        ]

    inventory = {
        "kind": "publication-carrier-inventory",
        "pdfSha256": "sha256:" + "a" * 64,
        "pages": [{"page": 1}],
        "figures": rows(figures),
        "tables": rows(tables),
    }
    graph = build_semantic_layout_graph(inventory)
    expected_nodes = [{"id": "page:1", "type": "PAGE", "page": 1}]
    for namespace, kind, entries in (
        ("figure", "FIGURE_CAPTION", inventory["figures"]),
        ("table", "TABLE_CAPTION", inventory["tables"]),
    ):
        expected_nodes.extend(
            {
                "id": f"{namespace}:{row['id']}",
                "type": kind,
                "page": row["page"],
                "line": row["line"],
                "text": row["captionLine"],
            }
            for row in entries
        )
    assert graph["nodes"] == expected_nodes
    assert graph["pdfSha256"] == inventory["pdfSha256"]
    # Independent pairwise duplicate oracle; namespace identities never alias.
    duplicates = {}
    for namespace, ids in (("figure", figures), ("table", tables)):
        for i, value in enumerate(ids):
            if any(value == other for other in ids[i + 1 :]):
                duplicates[f"{namespace}:{value}"] = sum(value == other for other in ids)
    expected_findings = [
        {
            "id": f"duplicate-node:{key}",
            "severity": "MAJOR",
            "predicate": "CAPTION_IDENTITY_UNIQUE",
            "evidence": {"count": count},
        }
        for key, count in sorted(duplicates.items())
    ]
    result = evaluate_semantic_layout_graph(graph)
    assert result["findings"] == expected_findings
    assert result["standing"] == ("FAIL" if duplicates else "PASS")
    assert result["pdfSha256"] == inventory["pdfSha256"]
    assert evaluate_semantic_layout_graph({**graph, "nodes": graph["nodes"][::-1]}) == result
