import copy
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "browser_control_port.py"
spec = importlib.util.spec_from_file_location("browser_control_port", SCRIPT)
mod = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(mod)


def test_contract_has_no_raw_cdp_domain_operations():
    contract = mod.load_contract()
    ids = [item["operationId"] for item in contract["operations"]]
    assert all(not item.lower().startswith("cdp.") for item in ids)
    assert "raw-cdp-is-not-the-browser-domain-api" in contract["nonClaims"]


def test_real_chrome_adapter_qualifies_bounded_browser_control_baseline():
    contract = mod.load_contract()
    adapter = next(
        item
        for item in contract["adapters"]
        if item["adapterId"] == "browser-harness-real-chrome-v1"
    )
    assert adapter["qualificationStanding"] == "QUALIFIED_BROWSER_CONTROL_BASELINE"
    assert set(adapter["qualifiedOperations"]) == {
        "readiness",
        "tabs.list",
        "page.observe-structured",
        "page.navigate",
        "page.click",
        "page.text-entry",
        "page.scroll",
        "page.back",
    }
    assert "provider.commit" not in adapter["implementationSupports"]
    assert "provider.commit" not in adapter["qualifiedOperations"]


def test_real_chrome_route_binds_to_control_port_adapter():
    routes = mod.load_browser_routes()
    route = routes["browser-harness-windows-real-chrome-v1"]
    assert route["controlPortAdapter"] == "browser-harness-real-chrome-v1"


def test_real_chrome_observation_is_qualified_but_authority_remains_false():
    value = mod.check_route_binding(
        "browser-harness-windows-real-chrome-v1",
        operation="page.observe-structured",
    )
    assert value["standing"] == "QUALIFIED_OPERATION"
    assert value["operationQualified"] is True
    assert value["authorityGranted"] is False
    assert value["browserEffectAuthorized"] is False
    assert value["providerEffectAuthorized"] is False
    assert value["executionDispatched"] is False


def test_real_chrome_bounded_interactions_are_qualified_but_not_authorized():
    for operation in (
        "page.navigate",
        "page.click",
        "page.text-entry",
        "page.scroll",
        "page.back",
    ):
        value = mod.check_route_binding(
            "browser-harness-windows-real-chrome-v1",
            operation=operation,
        )
        assert value["standing"] == "QUALIFIED_OPERATION"
        assert value["operationQualified"] is True
        assert value["authorityGranted"] is False
        assert value["browserEffectAuthorized"] is False
        assert value["providerEffectAuthorized"] is False
        assert value["executionDispatched"] is False

    commit = mod.check_route_binding(
        "browser-harness-windows-real-chrome-v1",
        operation="provider.commit",
    )
    assert commit["standing"] == "HOLD_OPERATION_UNSUPPORTED"
    assert commit["operationQualified"] is False


def test_browserless_bounded_browser_control_baseline_is_qualified_but_not_authorized():
    contract = mod.load_contract()
    adapter = next(
        item
        for item in contract["adapters"]
        if item["adapterId"] == "browser-use-browserless-v1"
    )
    assert adapter["qualificationStanding"] == "QUALIFIED_BROWSER_CONTROL_BASELINE"
    assert set(adapter["qualifiedOperations"]) == {
        "tabs.list",
        "page.observe-structured",
        "page.navigate",
        "page.click",
        "page.text-entry",
        "page.scroll",
        "page.back",
    }
    for operation in adapter["qualifiedOperations"]:
        value = mod.check_route_binding("browser-use-browserless-v1", operation=operation)
        assert value["standing"] == "QUALIFIED_OPERATION"
        assert value["operationQualified"] is True
        assert value["authorityGranted"] is False
        assert value["browserEffectAuthorized"] is False
        assert value["providerEffectAuthorized"] is False
        assert value["executionDispatched"] is False


def test_browserless_scroll_is_qualified_but_provider_commit_remains_outside_baseline():
    scroll = mod.check_route_binding("browser-use-browserless-v1", operation="page.scroll")
    assert scroll["implementationSupported"] is True
    assert scroll["standing"] == "QUALIFIED_OPERATION"
    assert scroll["operationQualified"] is True
    assert scroll["authorityGranted"] is False
    commit = mod.check_route_binding("browser-use-browserless-v1", operation="provider.commit")
    assert commit["implementationSupported"] is False
    assert commit["standing"] == "HOLD_OPERATION_UNSUPPORTED"


def test_browser_control_baseline_rejects_provider_commit_even_if_misconfigured():
    contract = mod.load_contract()
    mutated = copy.deepcopy(contract)
    adapter = next(
        item
        for item in mutated["adapters"]
        if item["adapterId"] == "browser-use-browserless-v1"
    )
    adapter["qualificationStanding"] = "QUALIFIED_BROWSER_CONTROL_BASELINE"
    adapter["implementationSupports"].append("provider.commit")
    adapter["qualifiedOperations"].append("provider.commit")
    # Re-run the loader validation through a temporary contract file.
    import json
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "browser-control-port.json"
        payload = {k: v for k, v in mutated.items() if k != "contractDigest"}
        path.write_text(json.dumps(payload), encoding="utf-8")
        try:
            mod.load_contract(path)
        except ValueError as error:
            assert "provider commit" in str(error).lower()
        else:
            raise AssertionError("browser-control baseline accepted provider.commit")


def test_route_feature_bindings_are_implementation_compatible():
    value = mod.validate_route_feature_bindings()
    assert value["healthy"] is True
    assert value["authorityGranted"] is False
    assert all(row["bindingValid"] for row in value["rows"])
    assert all(row["missingImplementationOperations"] == [] for row in value["rows"])


def test_cft_human_surface_does_not_overclaim_programmatic_browser_control_support():
    contract = mod.load_contract()
    adapter = next(
        item for item in contract["adapters"] if item["adapterId"] == "cft-human-session-v1"
    )
    assert adapter["implementationSupports"] == []
    assert adapter["qualifiedOperations"] == []
    value = mod.check_route_binding("cft-human-session-v1", operation="page.click")
    assert value["standing"] == "HOLD_OPERATION_UNSUPPORTED"
    assert value["implementationSupported"] is False


def test_future_bidi_adapter_is_not_materialized():
    contract = mod.load_contract()
    adapter = next(
        item for item in contract["adapters"] if item["adapterId"] == "webdriver-bidi-future-v1"
    )
    assert adapter["qualificationStanding"] == "NOT_MATERIALIZED"
    assert adapter["routeIds"] == []
    assert adapter["qualifiedOperations"] == []


def test_browser_router_selected_route_projects_control_port_adapter():
    # Static policy check: Browser Router must carry the adapter binding through selected route.
    source = (ROOT / "scripts" / "browser_capability_router.py").read_text()
    assert 'selected_route["controlPortAdapter"] = selected["controlPortAdapter"]' in source
