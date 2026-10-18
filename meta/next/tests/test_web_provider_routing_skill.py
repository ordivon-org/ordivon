from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT.parents[1] / ".agents" / "skills" / "web-provider-routing" / "SKILL.md"
SCRIPT = (
    ROOT.parents[1]
    / ".agents"
    / "skills"
    / "web-provider-routing"
    / "scripts"
    / "route.py"
)


def test_web_provider_routing_skill_uses_canonical_monorepo_owner() -> None:
    text = SKILL.read_text(encoding="utf-8")
    canonical = (
        "/root/projects/ordivon/.agents/skills/web-provider-routing/scripts/route.py"
    )
    retired = "/root/projects/ordivon-next/scripts/web_interaction_route.py"
    assert SCRIPT.is_file()
    assert text.count(canonical) == 6
    assert "--requires-existing-user-session" in text
    assert "windows_real_chrome" in text
    assert "browser.route.plan" in text
    assert "ordivon.browser-route-readiness-receipt" in text
    assert "receiptProvenanceVerified" in text
    assert retired not in text
