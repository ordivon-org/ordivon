from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
from tools.repo.agent_plugin import materialize as MODULE


class AgentPluginMaterializationTests(unittest.TestCase):
    def test_default_plugin_source_is_gateway_package(self) -> None:
        expected = ROOT / "services" / "gateway" / "packaging" / "ordivon-control-plane"
        self.assertEqual(MODULE.DEFAULT_PLUGIN, expected)
        MODULE.validate_plugin_skeleton(MODULE.DEFAULT_PLUGIN)

    def test_gateway_connection_contract(self) -> None:
        root = MODULE.DEFAULT_PLUGIN
        names = {p.name for p in root.iterdir()}
        assert names == {'plugin.json', 'mcp.json'}, names
        plugin = json.loads((root / 'plugin.json').read_text())
        mcp = json.loads((root / 'mcp.json').read_text())
        assert plugin['$schema'] == 'https://agent-plugins.org/schemas/1.0.0/plugin.schema.json'
        assert plugin['name'] == 'ordivon-control-plane'
        assert mcp['$schema'] == 'https://agent-plugins.org/schemas/1.0.0/mcp.schema.json'
        assert set(mcp['mcpServers']) == {'ordivon-gateway'}
        server = mcp['mcpServers']['ordivon-gateway']
        assert server == {'type': 'streamable-http', 'url': 'https://gateway-mcp.ordivon.com/mcp'}

    def _plugin(self, root: Path) -> Path:
        plugin = root / "plugin"
        plugin.mkdir()
        (plugin / "plugin.json").write_text(
            json.dumps(
                {"$schema": MODULE.PLUGIN_SCHEMA, "name": "test", "version": "1.0.0"}
            ),
            encoding="utf-8",
        )
        (plugin / "mcp.json").write_text(
            json.dumps({"$schema": MODULE.MCP_SCHEMA, "mcpServers": {}}),
            encoding="utf-8",
        )
        return plugin

    def _skills(self, root: Path) -> Path:
        skills = root / "skills-source"
        (skills / "alpha" / "references").mkdir(parents=True)
        (skills / "alpha" / "SKILL.md").write_text(
            "---\nname: alpha\ndescription: alpha skill\n---\n", encoding="utf-8"
        )
        (skills / "alpha" / "references" / "one.md").write_text(
            "one\n", encoding="utf-8"
        )
        (skills / "beta").mkdir()
        (skills / "beta" / "SKILL.md").write_text(
            "---\nname: beta\ndescription: beta skill\n---\n", encoding="utf-8"
        )
        MODULE.DEFAULT_SKILLS = skills
        return skills

    def test_omits_skills_unless_explicitly_composed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            output = root / "release" / "test-plugin"
            receipt = root / "receipts" / "test-plugin.json"
            value = MODULE.materialize(plugin, None, output, receipt)
            self.assertEqual(value["skillComposition"], "omitted")
            self.assertEqual(value["skillCount"], 0)
            self.assertIsNone(value["sourceOfTruth"])
            self.assertIsNone(value["skillSource"])
            self.assertFalse((output / "skills").exists())
            self.assertEqual(
                json.loads(receipt.read_text(encoding="utf-8"))["outputTreeDigest"],
                MODULE.tree_digest(output),
            )

    def test_cli_defaults_to_omitting_skills_and_requires_explicit_opt_in(self) -> None:
        with patch(
            "sys.argv", ["materialize_agent_plugin.py", "--output", "/tmp/plugin"]
        ):
            args = MODULE.parse_args()
            self.assertFalse(args.include_skills)
        with patch(
            "sys.argv",
            [
                "materialize_agent_plugin.py",
                "--output",
                "/tmp/plugin",
                "--include-skills",
            ],
        ):
            args = MODULE.parse_args()
            self.assertTrue(args.include_skills)

    def test_materializes_skills_without_receipt_inside_plugin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            output = root / "release" / "test-plugin"
            receipt = root / "receipts" / "test-plugin.json"
            value = MODULE.materialize(plugin, skills, output, receipt)
            self.assertEqual(value["skillComposition"], "included")
            self.assertEqual(value["skillCount"], 2)
            self.assertTrue((output / "skills" / "alpha" / "SKILL.md").is_file())
            self.assertTrue(
                (output / "skills" / "alpha" / "references" / "one.md").is_file()
            )
            self.assertTrue((output / "skills" / "beta" / "SKILL.md").is_file())
            self.assertFalse((output / "receipt.json").exists())
            self.assertEqual(
                json.loads(receipt.read_text(encoding="utf-8"))["outputTreeDigest"],
                MODULE.tree_digest(output),
            )

    def test_skill_receipt_describes_materialized_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            output = root / "release"
            receipt = root / "receipt.json"
            original_replace = MODULE.os.replace

            def replace_and_edit_source(source, destination):
                original_replace(source, destination)
                (skills / "alpha" / "references" / "one.md").write_text(
                    "changed source after publication", encoding="utf-8"
                )

            with patch.object(MODULE.os, "replace", side_effect=replace_and_edit_source):
                value = MODULE.materialize(plugin, skills, output, receipt)

            self.assertEqual(value["outputTreeDigest"], MODULE.tree_digest(output))
            for skill in value["skills"]:
                materialized = output / "skills" / skill["name"]
                self.assertEqual(skill["packageDigest"], MODULE.tree_digest(materialized))
                self.assertEqual(skill["fileCount"], len(MODULE.tree_manifest(materialized)))
            self.assertEqual(
                (output / "skills" / "alpha" / "references" / "one.md").read_text(),
                "one\n",
            )
            self.assertEqual(json.loads(receipt.read_text()), value)

    def test_repeated_materialization_is_byte_stable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            first = MODULE.materialize(
                plugin, skills, root / "release-a", root / "receipt-a.json"
            )
            second = MODULE.materialize(
                plugin, skills, root / "release-b", root / "receipt-b.json"
            )
            self.assertEqual(first["outputTreeDigest"], second["outputTreeDigest"])
            self.assertEqual(
                MODULE.tree_manifest(root / "release-a"),
                MODULE.tree_manifest(root / "release-b"),
            )

    def test_refuses_receipt_inside_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            output = root / "release"
            with self.assertRaises(SystemExit):
                MODULE.materialize(plugin, skills, output, output / "receipt.json")

    def test_refuses_existing_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            output = root / "release"
            output.mkdir()
            with self.assertRaises(SystemExit):
                MODULE.materialize(plugin, skills, output, root / "receipt.json")

    def test_refuses_skill_without_skill_md(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            (skills / "broken").mkdir()
            with self.assertRaises(SystemExit):
                MODULE.materialize(
                    plugin, skills, root / "release", root / "receipt.json"
                )

    def test_refuses_symlink_in_skill_package(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            (skills / "alpha" / "escape").symlink_to(root / "outside")
            with self.assertRaises(SystemExit):
                MODULE.materialize(
                    plugin, skills, root / "release", root / "receipt.json"
                )

    def test_refuses_source_plugin_with_skills_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            (plugin / "skills").mkdir()
            (plugin / "skills" / "unexpected.txt").write_text(
                "duplicate source\n", encoding="utf-8"
            )
            with self.assertRaises(SystemExit):
                MODULE.materialize(
                    plugin, skills, root / "release", root / "receipt.json"
                )

    def test_refuses_empty_source_plugin_skills_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            (plugin / "skills").mkdir()
            with self.assertRaises(SystemExit):
                MODULE.materialize(
                    plugin, None, root / "release", root / "receipt.json"
                )

    def test_refuses_noncanonical_included_skills_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            canonical_skills = self._skills(root)
            external_skills = root / "external-skills"
            shutil.copytree(canonical_skills, external_skills)
            self.assertNotEqual(canonical_skills.resolve(), external_skills.resolve())
            with self.assertRaises(SystemExit):
                MODULE.materialize(
                    plugin, external_skills, root / "release", root / "receipt.json"
                )

    def test_refuses_symlink_canonical_skills_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            real_skills = self._skills(root)
            canonical_link = root / "canonical-skills"
            canonical_link.symlink_to(real_skills, target_is_directory=True)
            MODULE.DEFAULT_SKILLS = canonical_link
            with self.assertRaises(SystemExit):
                MODULE.materialize(
                    plugin, canonical_link, root / "release", root / "receipt.json"
                )

    def test_materializes_only_explicitly_selected_canonical_skill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            output = root / "release" / "test-plugin"
            receipt = root / "receipts" / "test-plugin.json"
            value = MODULE.materialize(
                plugin,
                skills,
                output,
                receipt,
                selected_skill_names=["beta"],
            )
            self.assertEqual(value["skillComposition"], "selected")
            self.assertEqual(value["skillSelection"], ["beta"])
            self.assertEqual(value["skillCount"], 1)
            self.assertTrue((output / "skills" / "beta" / "SKILL.md").is_file())
            self.assertFalse((output / "skills" / "alpha").exists())

    def test_selected_skill_must_exist_in_canonical_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            with self.assertRaises(SystemExit):
                MODULE.materialize(
                    plugin,
                    skills,
                    root / "release",
                    root / "receipt.json",
                    selected_skill_names=["missing"],
                )

    def test_selected_skill_names_are_deduplicated_and_sorted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plugin = self._plugin(root)
            skills = self._skills(root)
            value = MODULE.materialize(
                plugin,
                skills,
                root / "release",
                root / "receipt.json",
                selected_skill_names=["beta", "alpha", "beta"],
            )
            self.assertEqual(value["skillSelection"], ["alpha", "beta"])
            self.assertEqual(value["skillCount"], 2)

    def test_cli_skill_selection_is_explicit_and_exclusive_with_all_skills(
        self,
    ) -> None:
        with patch(
            "sys.argv",
            [
                "materialize_agent_plugin.py",
                "--output",
                "/tmp/plugin",
                "--skill",
                "method-router",
            ],
        ):
            args = MODULE.parse_args()
            self.assertEqual(args.skill, ["method-router"])
            self.assertFalse(args.include_skills)

        with patch(
            "sys.argv",
            [
                "materialize_agent_plugin.py",
                "--output",
                "/tmp/plugin",
                "--include-skills",
                "--skill",
                "method-router",
            ],
        ):
            with self.assertRaises(SystemExit):
                MODULE.parse_args()


if __name__ == "__main__":
    unittest.main()
