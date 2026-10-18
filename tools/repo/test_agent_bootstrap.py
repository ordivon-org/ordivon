#!/usr/bin/env python3
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENTS = ROOT / "AGENTS.md"
SOCIAL_SKILL = ROOT / ".agents" / "skills" / "social-work-collaboration" / "SKILL.md"


class AgentBootstrapTests(unittest.TestCase):
    def test_root_bootstrap_points_agents_to_project_scoped_host_collaboration_skill(self) -> None:
        text = AGENTS.read_text(encoding="utf-8")
        self.assertIn("social-work-collaboration", text)
        self.assertIn("workspaceId=ordivon-next", text)

    def test_host_collaboration_skill_preserves_owner_boundaries(self) -> None:
        text = SOCIAL_SKILL.read_text(encoding="utf-8")
        self.assertIn("Work topology != social topology != attention topology", text)
        self.assertIn("An acknowledgement is not a vote or acceptance.", text)
        self.assertIn("Runtime owns physical execution.", text)
        self.assertIn("Domain owners own scientific, financial, game, publication, or other domain truth.", text)


if __name__ == "__main__":
    unittest.main()
