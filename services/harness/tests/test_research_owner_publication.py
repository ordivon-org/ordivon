from __future__ import annotations

import hashlib
import json
import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CURRENT = ROOT / "research" / "authority" / "CURRENT.json"
OWNER = "research-owner:harness"
AUTHORITY = "authority:ordivon:research-owner:harness"


class ResearchOwnerPublicationTests(unittest.TestCase):
    def _publication(self) -> tuple[dict[str, object], dict[str, object], Path]:
        current = json.loads(CURRENT.read_text(encoding="utf-8"))
        publication_path = ROOT / "research" / current["publication"]
        publication = json.loads(publication_path.read_text(encoding="utf-8"))
        return current, publication, publication_path

    def test_current_pointer_binds_exact_immutable_publication(self) -> None:
        current, _publication, publication_path = self._publication()
        self.assertIs(type(current["schemaVersion"]), int)
        self.assertEqual(current["schemaVersion"], 1)
        self.assertEqual(current["kind"], "ordivon.research-owner-current")
        self.assertEqual(current["ownerResearchRef"], OWNER)
        self.assertEqual(current["authorityRef"], AUTHORITY)
        self.assertTrue(str(current["publication"]).startswith("authority/publications/"))
        self.assertNotIn("..", Path(str(current["publication"])).parts)

        payload = publication_path.read_bytes()
        observed = "sha256:" + hashlib.sha256(payload).hexdigest()
        self.assertEqual(observed, current["currentAuthorityVersionRef"])
        self.assertEqual(
            publication_path.name,
            str(current["currentAuthorityVersionRef"]).removeprefix("sha256:") + ".json",
        )

    def test_publication_preserves_owner_native_recovery_and_boundaries(self) -> None:
        _current, publication, _path = self._publication()
        self.assertIs(type(publication["schemaVersion"]), int)
        self.assertEqual(publication["schemaVersion"], 1)
        self.assertEqual(publication["kind"], "ordivon.research-owner-publication")
        self.assertEqual(publication["ownerResearchRef"], OWNER)
        self.assertEqual(publication["authorityRef"], AUTHORITY)
        recovery = publication["currentRecovery"]
        self.assertEqual(recovery["targetRole"], "OWNER_RESEARCH_CORPUS")
        locator = Path(recovery["locator"])
        self.assertFalse(locator.is_absolute())
        self.assertNotIn("..", locator.parts)
        self.assertTrue((ROOT / locator).resolve().is_relative_to(ROOT / "research"))
        self.assertTrue((ROOT / locator).is_file())

        source = publication["source"]
        self.assertEqual(source["kind"], "git")
        self.assertEqual(source["corpusRoot"], "research")
        self.assertTrue(source["authorityBranch"].startswith("refs/heads/"))
        self.assertRegex(source["sourceRevision"], re.compile(r"^[0-9a-f]{40}$"))
        self.assertIsInstance(source["repository"], str)
        self.assertTrue(source["repository"])
        # A publication's Git provenance is not the current monorepo tip.

    def test_current_research_statements_have_unique_typed_identity(self) -> None:
        _current, publication, _path = self._publication()
        statements = publication["statements"]
        identities = set()
        for item in statements:
            identity = (item["subjectRef"], item["predicate"])
            self.assertTrue(all(isinstance(value, str) and value for value in identity))
            self.assertNotIn(identity, identities)
            identities.add(identity)
            if item["predicate"].startswith("STANDING:"):
                self.assertIs(type(item["value"]), bool)
        values = {(item["subjectRef"], item["predicate"]): item["value"] for item in statements}
        self.assertEqual(values[(OWNER, "OWNER_BINDING")], "harness")
        self.assertIs(values[(OWNER, "STANDING:CURRENT")], True)
        for closeout in publication["closeouts"]:
            scopes = set()
            for row in closeout["closure"]:
                scope, status = row["scope"], row["status"]
                self.assertIsInstance(scope, str)
                self.assertIsInstance(status, str)
                self.assertTrue(scope and status)
                self.assertNotIn(scope, scopes)
                scopes.add(scope)


if __name__ == "__main__":
    unittest.main()
