"""Real Chromium tracer bullet for Digital Presence (test-only, no live accounts).

One fully route-fulfilled .invalid page exercises the exact Harness ToolProgram
used by the synthetic provider: browser process crash/restart, action evidence,
semantic readback, identity switch and uncertain delivery.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from anc_canonical import canonical_digest
from ordivon_harness.agent_tool_observation import HarnessToolObservation
from ordivon_harness.tool_program_recovery import (
    HarnessToolProgramActionExecutor,
    recover_tool_program_action,
)

from test_digital_presence_simulated_slice import (
    TOOLS,
    SimulatedEnvironment,
    load_observation_prefix,
    next_observation,
    program,
    save_observation_prefix,
)

CHROMIUM = Path(
    "/root/.cache/ms-playwright/chromium_headless_shell-1243/"
    "chrome-headless-shell-linux64/chrome-headless-shell"
)
URL = "https://reader.ordivon.invalid/"
PAGE_HTML = """<!doctype html><title>Ordivon test reader</title>
<h1>Reading</h1><button aria-label="Open library">Open library</button>
<p data-testid="page" role="status"></p><script>
document.querySelector('[data-testid="page"]').textContent =
 localStorage.getItem('currentPage') || 'home';
document.querySelector('button').onclick = () => {
 localStorage.setItem('currentPage','library');
 localStorage.setItem('clickCount',
  String(Number(localStorage.getItem('clickCount') || '0') + 1));
 document.querySelector('[data-testid="page"]').textContent='library';
};</script>"""


class ChromiumAdapter(SimulatedEnvironment):
    """Real Chrome-backed implementation of the same four test Tool contracts."""

    def __init__(self, root: Path, context, *, no_effect=False, uncertain=False) -> None:
        super().__init__(root)
        self.no_effect, self.uncertain = no_effect, uncertain
        self.page = context.pages[0] if context.pages else context.new_page()
        self.page.route(
            "https://reader.ordivon.invalid/**",
            lambda route: route.fulfill(
                body=PAGE_HTML, status=200, content_type="text/html"
            ),
        )
        self.page.goto(URL)

    def execute(self, call, *, step_id: str) -> HarnessToolObservation:
        self.calls.append(call.name)
        binding = self._read(self.binding)
        params = call.arguments
        if any(
            params.get(k) != binding[k]
            for k in ("agentId", "environmentId", "accountRef")
        ):
            return HarnessToolObservation(
                tool_call_id=call.tool_call_id,
                tool_name=call.name,
                status="rejected",
                structured_content={"reason": "changed identity binding"},
            )

        observed = self.page.get_by_test_id("page").inner_text()
        status = "observed"
        if call.name == "sim.observe":
            visual = self.page.screenshot()
            ax = self.page.locator("body").aria_snapshot()
            content = {
                **binding,
                "page": observed,
                "stateDigest": canonical_digest(
                    {"page": observed, "url": self.page.url}
                ),
                "visualEvidence": "sha256:" + hashlib.sha256(visual).hexdigest(),
                "accessibilityTreeDigest": canonical_digest({"tree": ax}),
            }
        elif call.name == "sim.tap":
            if params["target"] != "library":
                status, content = "rejected", {"reason": "unknown target"}
            else:
                if not self.no_effect:
                    self.page.get_by_role("button", name="Open library").click()
                if self.uncertain:
                    status = "unknown"
                content = {
                    "providerExit": 0,
                    "executionAttempted": True,
                    "effectReceiptRef": f"browser-local-test:{step_id}",
                }
        elif call.name == "sim.verify":
            changed = (
                params["beforePage"] == "home"
                and params["afterPage"] == "library"
                and self.page.get_by_test_id("page").inner_text() == "library"
            )
            status = "observed" if changed else "unknown"
            content = {
                "verdict": "PASS" if changed else "FAIL",
                "targetPredicate": "fresh-real-dom-transition",
                "verifiedBy": "real-chromium-dom-readback",
            }
        elif call.name == "sim.checkpoint":
            if (
                params["verdict"] != "PASS"
                or params["page"] != "library"
                or self.page.get_by_test_id("page").inner_text() != "library"
            ):
                status, content = "rejected", {
                    "reason": "missing current semantic verification"
                }
            else:
                experience = {
                    **binding,
                    "lastPage": "library",
                    "source": "real-chromium-fake-site",
                }
                self._save(self.experience, experience)
                content = {
                    "experienceRef": "browser-local-test:reader",
                    "experienceDigest": canonical_digest(experience),
                }
        else:
            raise AssertionError("Unadmitted browser action")
        return HarnessToolObservation(
            tool_call_id=call.tool_call_id,
            tool_name=call.name,
            status=status,
            structured_content=content,
        )


def _launch(profile: Path, *, mobile: bool = False):
    if not CHROMIUM.is_file():
        pytest.skip("Node has no version-matched existing Chromium executable")
    playwright = sync_playwright().start()
    try:
        mobile_options = (
            {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}
            if mobile
            else {}
        )
        context = playwright.chromium.launch_persistent_context(
            str(profile),
            headless=True,
            executable_path=str(CHROMIUM),
            args=["--no-sandbox"],
            **mobile_options,
        )
    except BaseException:
        playwright.stop()
        raise
    return playwright, context


def _stop(playwright, context) -> None:
    context.close()
    playwright.stop()


@pytest.mark.node_qualification
def test_browser_restart_recovers_exact_durable_program_without_reclick(tmp_path: Path):
    profile = tmp_path / "profile"
    first, context = _launch(profile)
    try:
        bridge = ChromiumAdapter(tmp_path / "binding", context)
        action = program()
        observations = (next_observation(action, (), bridge),)
        observations += (next_observation(action, observations, bridge),)
        assert observations[0].structured_content["page"] == "home"
        assert observations[0].structured_content["visualEvidence"].startswith("sha256:")
        assert bridge.page.evaluate("localStorage.getItem('clickCount')") == "1"
        save_observation_prefix(tmp_path / "observations.json", observations)
    finally:
        _stop(first, context)

    # New Playwright client and *new Chrome process*, same profile.
    second, context = _launch(profile)
    try:
        bridge = ChromiumAdapter(tmp_path / "binding", context)
        assert bridge.page.get_by_test_id("page").inner_text() == "library"
        observations = load_observation_prefix(tmp_path / "observations.json")
        action = program()
        recovered = recover_tool_program_action(action, observations)
        assert recovered.next_call is not None
        assert recovered.next_call.name == "sim.observe"
        while not recovered.terminal:
            observations += (next_observation(action, observations, bridge),)
            recovered = recover_tool_program_action(action, observations)
        assert recovered.terminal_result is not None
        assert recovered.terminal_result.status == "completed"
        assert recovered.terminal_result.output["verified"] == "PASS"
        assert "sim.tap" not in bridge.calls
        assert bridge.page.evaluate("localStorage.getItem('clickCount')") == "1"
        assert bridge._read(bridge.experience)["lastPage"] == "library"
        assert observations[2].structured_content[
            "accessibilityTreeDigest"
        ].startswith("sha256:")
    finally:
        _stop(second, context)


@pytest.mark.node_qualification
def test_browser_provider_exit_zero_but_no_ui_change_stops(tmp_path: Path):
    player, context = _launch(tmp_path / "profile")
    try:
        bridge = ChromiumAdapter(tmp_path / "binding", context, no_effect=True)
        result = HarnessToolProgramActionExecutor(bridge, TOOLS).execute(
            program(), remaining_tool_calls=5, step_prefix="browser-local"
        )
        assert result.status == "unknown"
        assert result.observations[1].structured_content["providerExit"] == 0
        assert result.observations[-1].structured_content["verdict"] == "FAIL"
        assert not bridge.experience.exists()
    finally:
        _stop(player, context)


@pytest.mark.node_qualification
def test_browser_real_click_unknown_delivery_not_automatically_repeated(tmp_path: Path):
    player, context = _launch(tmp_path / "profile")
    try:
        bridge = ChromiumAdapter(tmp_path / "binding", context, uncertain=True)
        action = program()
        observations = (next_observation(action, (), bridge),)
        observations += (next_observation(action, observations, bridge),)
        recovered = recover_tool_program_action(action, observations)
        assert recovered.terminal_result is not None
        assert recovered.terminal_result.status == "unknown"
        assert bridge.page.evaluate("localStorage.getItem('clickCount')") == "1"
        assert bridge.calls.count("sim.tap") == 1
        assert not bridge.experience.exists()
    finally:
        _stop(player, context)


@pytest.mark.node_qualification
def test_browser_identity_swap_blocks_effect_before_click(tmp_path: Path):
    player, context = _launch(tmp_path / "profile")
    try:
        bridge = ChromiumAdapter(tmp_path / "binding", context)
        action = program()
        observations = (next_observation(action, (), bridge),)
        swapped = bridge._read(bridge.binding)
        swapped["accountRef"] = "account:demo-bob"
        bridge._save(bridge.binding, swapped)
        observations += (next_observation(action, observations, bridge),)
        recovered = recover_tool_program_action(action, observations)
        assert recovered.terminal_result is not None
        assert recovered.terminal_result.status == "rejected"
        assert bridge.page.get_by_test_id("page").inner_text() == "home"
        assert bridge.page.evaluate("localStorage.getItem('clickCount')") is None
    finally:
        _stop(player, context)


@pytest.mark.node_qualification
def test_touch_mobile_viewport_uses_same_admitted_program(tmp_path: Path):
    """Chromium touch emulation is NOT an Android OS/emulator qualification."""
    player, context = _launch(tmp_path / "profile", mobile=True)
    try:
        bridge = ChromiumAdapter(tmp_path / "binding", context)
        assert bridge.page.viewport_size == {"width": 390, "height": 844}
        assert bridge.page.evaluate("matchMedia('(pointer: coarse)').matches")
        result = HarnessToolProgramActionExecutor(bridge, TOOLS).execute(
            program(), remaining_tool_calls=5, step_prefix="touch-chromium"
        )
        assert result.status == "completed"
        assert result.output["verified"] == "PASS"
        assert bridge.page.get_by_test_id("page").inner_text() == "library"
        assert bridge._read(bridge.experience)["lastPage"] == "library"
    finally:
        _stop(player, context)


@pytest.mark.node_qualification
def test_browser_profiles_keep_independent_history(tmp_path: Path):
    """An agent's storage profile is not the browser-wide singleton."""
    first, context_a = _launch(tmp_path / "alice")
    try:
        alice = ChromiumAdapter(tmp_path / "alice-bind", context_a)
        alice.page.get_by_role("button", name="Open library").click()
        assert alice.page.get_by_test_id("page").inner_text() == "library"
        assert alice.page.evaluate("localStorage.getItem('clickCount')") == "1"
    finally:
        _stop(first, context_a)
    second, context_b = _launch(tmp_path / "bob")
    try:
        bob = ChromiumAdapter(tmp_path / "bob-bind", context_b)
        assert bob.page.get_by_test_id("page").inner_text() == "home"
        assert bob.page.evaluate("localStorage.getItem('clickCount')") is None
    finally:
        _stop(second, context_b)
    third, context_a_again = _launch(tmp_path / "alice")
    try:
        alice_again = ChromiumAdapter(tmp_path / "alice-bind", context_a_again)
        assert alice_again.page.get_by_test_id("page").inner_text() == "library"
        assert alice_again.page.evaluate("localStorage.getItem('clickCount')") == "1"
    finally:
        _stop(third, context_a_again)


@pytest.mark.node_qualification
def test_browser_account_swap_after_verification_blocks_checkpoint(tmp_path: Path):
    player, context = _launch(tmp_path / "profile")
    try:
        bridge = ChromiumAdapter(tmp_path / "binding", context)
        action = program()
        observations: tuple[HarnessToolObservation, ...] = ()
        for _ in range(4):
            observations += (next_observation(action, observations, bridge),)
        assert observations[-1].structured_content["verdict"] == "PASS"
        forged_binding = bridge._read(bridge.binding)
        forged_binding["accountRef"] = "account:demo-bob"
        bridge._save(bridge.binding, forged_binding)
        observations += (next_observation(action, observations, bridge),)
        recovered = recover_tool_program_action(action, observations)
        assert recovered.terminal_result is not None
        assert recovered.terminal_result.status == "rejected"
        assert not bridge.experience.exists()
    finally:
        _stop(player, context)
