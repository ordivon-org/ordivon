"""Derived source problems and typed relation projections."""

import pathlib
import subprocess
import unittest

from tools.repo import exhaustive_coverage as M

ROOT = pathlib.Path(__file__).resolve().parents[2]


class DerivedProblemLegoFrontierTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.sha = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
            text=True,
        ).strip()
        cls.inventory = M.classification(ROOT, cls.sha)
        cls.result = M.derived_problem_legos(cls.inventory, repo=ROOT)

    def test_every_tracked_git_source_is_mapped_to_one_recursive_cell(self) -> None:
        output = self.result
        summary = output["summary"]
        self.assertEqual(output["sourceCut"], self.sha)
        self.assertEqual(output["sourceTree"], self.inventory["sourceTree"])
        self.assertFalse(output["proofReuseAdmissible"])
        self.assertEqual(summary["trackedPaths"], summary["countedPaths"])
        self.assertEqual(summary["trackedPaths"], len(output["sourcePathCellIndex"]))
        self.assertEqual(summary["recursiveSourceCells"], len(output["sourceCells"]))
        refs = {cell["sourceCellRef"] for cell in output["sourceCells"]}
        self.assertEqual(len(refs), len(output["sourceCells"]))
        self.assertTrue(set(output["sourcePathCellIndex"].values()) <= refs)

    def test_problem_refs_are_unique_and_bound_to_observed_cells_or_plans(self) -> None:
        output = self.result
        refs = {cell["sourceCellRef"] for cell in output["sourceCells"]}
        problems = output["problemLegos"]
        self.assertEqual(len({p["problemRef"] for p in problems}), len(problems))
        self.assertEqual(output["summary"]["issueRecords"], len(problems))
        self.assertEqual(output["summary"]["issueKinds"].get(
            "RECURSIVE_SOURCE_CELL_ISSUE"), len([
                x for x in problems if x["kind"] == "RECURSIVE_SOURCE_CELL_ISSUE"]))
        self.assertEqual(output["summary"]["issueKinds"].get(
            "PLAN_NODE_DECLARATION_ISSUE"), len([
                x for x in self.inventory["semanticPlans"]["nodes"] if x["problems"]]))
        for problem in problems:
            if "sourceCellRef" in problem:
                self.assertIn(problem["sourceCellRef"], refs)
            self.assertEqual(problem["callSemanticsStanding"], "NOT_YET_QUALIFIED")
            self.assertEqual(
                problem["remediationStanding"], "DEFER_UNTIL_JOINT_CALL_SEMANTICS")
        node_refs = {x["nodeRef"] for x in self.inventory["semanticPlans"]["nodes"]}
        self.assertTrue(
            all(x["nodeRef"] in node_refs for x in problems if "nodeRef" in x))

    def test_recursive_edges_are_physical_only_and_plan_edges_never_calls(self) -> None:
        output = self.result
        refs = {cell["sourceCellRef"] for cell in output["sourceCells"]}
        parents = {cell["sourceCellRef"]: cell["parentSourceCellRef"]
                   for cell in output["sourceCells"]}
        self.assertEqual(len(output["sourceContainment"]),
                         output["summary"]["hierarchyRelations"])
        for edge in output["sourceContainment"]:
            self.assertIn(edge["child"], refs)
            self.assertIn(edge["parent"], refs)
            self.assertEqual(parents[edge["child"]], edge["parent"])
            self.assertEqual(edge["callStanding"], "NOT_ESTABLISHED")
            self.assertNotEqual(edge["child"], edge["parent"])
        self.assertEqual(len(output["declaredPlanEdgesNotActualCalls"]),
                         output["summary"]["declaredPlanEdges"])
        self.assertTrue(all(e["runtimeCallStanding"] == "NOT_ESTABLISHED"
                            and e["effectStanding"] == "UNKNOWN"
                            for e in output["declaredPlanEdgesNotActualCalls"]))
        self.assertFalse(output["summary"]["crossPlanReuseIsError"])

    def test_missing_local_plan_is_review_not_authority(self) -> None:
        recorded = {
            x["sourceZone"] for x in self.result["problemLegos"]
            if x["kind"] == "LOCAL_PLAN_MAPPING_REVIEW"
        }
        expected = {"ROOT:" + name for name in self.inventory["summary"][
            "registeredRootsWithoutLocalLegoPlan"]}
        self.assertEqual(recorded, expected)
        self.assertIn("installation", self.result["truthBoundary"])
        self.assertTrue(self.result["summary"]["missingInstalledAndDynamicCallClosure"])

    def test_each_declared_gap_has_one_typed_problem_question(self) -> None:
        rows = self.result["declarationFieldQuestions"]
        expected = {(node["nodeRef"], tag) for node in self.inventory["semanticPlans"]["nodes"]
                    for tag in node["problems"]}
        actual = {(q["nodeRef"], q["missingDeclarationTag"]) for q in rows}
        self.assertEqual(actual, expected)
        self.assertEqual(len(rows), len(expected))
        self.assertEqual(len(rows), self.result["summary"]["declarationFieldQuestions"])
        parents = {q["problemRef"] for q in self.result["problemLegos"]}
        self.assertTrue(all(q["parentProblemRef"] in parents for q in rows))
        self.assertTrue(all(q["relation"] == "DECLARED_FIELD_NOT_FOUND_NOT_RUNTIME_ABSENCE"
                            for q in rows))
        self.assertTrue(all(q["actualConsumerStanding"] == "UNKNOWN" for q in rows))

    def test_structure_mapping_review_covers_every_declared_unrealized_path(self) -> None:
        rows = self.result["mappingDeclarationReviews"]
        self.assertEqual(len(rows), self.result["summary"]["mappingDeclarationReviews"])
        self.assertEqual(len({r["reviewRef"] for r in rows}), len(rows))
        counts = __import__("collections").Counter()
        for item in rows:
            counts[item["problemTag"]] += item["matchedPathCount"]
            self.assertTrue(item["sourceMembersDigest"].startswith("sha256:"))
            self.assertTrue(item["sourceCellRefs"])
            self.assertEqual(item["consumerStanding"], "UNKNOWN")
            self.assertEqual(item["installedStanding"], "UNKNOWN")
            self.assertEqual(item["relation"],
                             "STRUCTURE_DECLARATION_TO_SOURCE_NOT_REALIZED_MOVE")
        expected = self.inventory["summary"]["sourceProblemCounts"]
        self.assertEqual(counts["DECLARED_MOVE_CONSUMER_QUALIFICATION_REQUIRED"],
                         expected["PHYSICAL_MOVE_NOT_REALIZED_OR_CONSUMER_NOT_CUT_OVER"])
        self.assertEqual(counts["DECLARED_SPLIT_CONSUMER_QUALIFICATION_REQUIRED"],
                         expected.get("STRUCTURE_SPLIT_REQUIRES_CONSUMER_WITNESS", 0))

    def test_cross_plan_repeated_short_ids_are_not_identified_as_same_lego(self) -> None:
        rows = self.result["crossPlanIdentityScopeReviews"]
        src = self.inventory["semanticPlans"]["sameLocalIdAcrossPlans"]
        self.assertEqual({q["localId"] for q in rows}, set(src))
        self.assertEqual(len(rows), self.result["summary"]["crossPlanIdentityScopeReviews"])
        self.assertEqual(len({q["reviewRef"] for q in rows}), len(rows))
        for row in rows:
            self.assertEqual(row["scopedNodeRefs"], src[row["localId"]])
            self.assertEqual(row["collisionStanding"],
                             "REVIEW_REQUIRED_NOT_PROVEN_CONFLICT")

    def test_deterministic_and_proposal_is_explicit_not_installed(self) -> None:
        a = self.result
        b = M.derived_problem_legos(self.inventory, repo=ROOT)
        self.assertEqual(a, b)
        with self.assertRaisesRegex(ValueError, "exact"):
            M.classification(ROOT, "HEAD")
        with self.assertRaisesRegex(ValueError, "proposal"):
            M.derived_problem_legos(self.inventory, repo=ROOT, use_proposal=True)
        with self.assertRaises(ValueError):
            M.derived_problem_legos(self.inventory, repo=ROOT, max_depth=13)

    def test_recursive_view_identity_includes_decomposition_policy(self) -> None:
        # Same exact Git source objects can be grouped differently without
        # introducing a new semantic LEGO, owner or verified consumer.
        current = self.result
        finer = M.derived_problem_legos(
            self.inventory, repo=ROOT, max_files=18, max_depth=6)
        assert current["sourceCut"] == finer["sourceCut"]
        assert current["sourceTree"] == finer["sourceTree"]
        assert current["sourcePathDigest"] == finer["sourcePathDigest"]
        assert current["sourceCellDecomposition"] == {
            "maxCellFiles": 24,
            "maxCellDepth": 6,
            "identityStanding": "VIEW_PARAMETERS_NOT_SEMANTIC_LEGO_IDENTITY"}
        assert finer["sourceCellDecomposition"]["maxCellFiles"] == 18
        assert finer["sourceCellDecomposition"]["maxCellDepth"] == 6
        assert set(current["sourcePathCellIndex"]) == set(
            finer["sourcePathCellIndex"])
        assert not current["proofReuseAdmissible"]
        assert not finer["proofReuseAdmissible"]

    def test_cli_summary_has_no_hidden_static_snapshot_or_unproved_edges(self) -> None:
        data = subprocess.check_output([
            "python3", str(ROOT / "tools/repo/exhaustive_coverage.py"),
            "--source-cut", self.sha, "--problem-legos", "--summary",
            "--repo", str(ROOT),
        ], text=True)
        output = __import__("json").loads(data)
        self.assertEqual(output["summary"], self.result["summary"])
        self.assertNotIn("sourceCells", output)
        self.assertNotIn("problemLegos", output)
        self.assertNotIn("sourcePathCellIndex", output)
        self.assertNotIn("declarationFieldQuestions", output)
        self.assertNotIn("mappingDeclarationReviews", output)
        self.assertNotIn("crossPlanIdentityScopeReviews", output)


class StableSourceProblemQuestionTests(unittest.TestCase):
    """Stable navigation question identity != member version or semantic LEGO."""

    @classmethod
    def setUpClass(cls):
        cls.old_cut = "4e76f8bd6ebcc65b201ff9253314c2b5a82f08ab"
        cls.new_cut = "d0c87351ac36ce157bbd7b0ca195ec19aae16b78"
        cls.old = M.derived_problem_legos(
            M.classification(ROOT, cls.old_cut), repo=ROOT
        )
        cls.new = M.derived_problem_legos(
            M.classification(ROOT, cls.new_cut), repo=ROOT
        )

    @staticmethod
    def source_issues(frontier):
        rows = [x for x in frontier["problemLegos"]
                if x["kind"] == "RECURSIVE_SOURCE_CELL_ISSUE"]
        return {(x["sourceZone"], x["physicalPrefix"]): x for x in rows}

    def test_known_source_change_keeps_question_but_invalidates_member_evidence(self):
        before = self.source_issues(self.old)
        after = self.source_issues(self.new)
        changed = [
            (before[k], after[k]) for k in before.keys() & after.keys()
            if before[k]["sourceCellRef"] != after[k]["sourceCellRef"]
            and set(before[k]["issueTags"]) & set(after[k]["issueTags"])
        ]
        assert len(changed) >= 5
        assert any(a["physicalPrefix"] == "tools/repo/" for a, _ in changed)
        for old, new in changed:
            assert old["sourceScopeQuestionRef"] == new["sourceScopeQuestionRef"]
            assert old["problemRef"] != new["problemRef"]
            assert old["sourceCellRef"] != new["sourceCellRef"]
            assert old["sourceScopeIdentityStanding"] == (
                "PHYSICAL_LOCATION_QUESTION_NOT_SEMANTIC_LEGO"
            )
        assert not self.old["proofReuseAdmissible"]
        assert not self.new["proofReuseAdmissible"]

    def test_problem_question_id_is_unique_within_exact_git_cut(self):
        for frontier in (self.old, self.new):
            issues = self.source_issues(frontier)
            refs = [r["sourceScopeQuestionRef"] for r in issues.values()]
            assert len(refs) == len(set(refs))
            assert all(r.startswith("problem:source-scope:") for r in refs)
            assert all(x["sourceCellRef"].startswith("source-cell:sha256:")
                       for x in issues.values())

    def test_scoped_question_is_accepted_but_resolves_to_current_versioned_problem(self):
        import copy
        row = self.source_issues(self.new)[("UNASSIGNED", "tools/repo/")]
        obs = {
            "authorityRef": "git:main-candidate",
            "subjectRef": "source/tools/repo",
            "observationKind": "STATIC_DYNAMIC_CONSUMER_CANDIDATE",
            "observationRevision": self.new_cut,
            "witnessRef": "job-12345678",
            "observedAt": "2026-10-28T08:00:00Z",
            "candidateProblemRef": row["sourceScopeQuestionRef"],
            "observedFacts": {"sourceCut": self.new_cut},
        }
        base = {
            "kind": "ordivon.external-authority-observations-r1",
            "subjectSourceCut": self.new_cut,
            "observations": [obs],
        }
        result = M.join_observed_authorities(self.new, base)
        link = result["observationJoin"]["candidateAssociations"][0]
        assert link["toProblemRef"] == row["problemRef"]
        assert link["sourceScopeQuestionRef"] == row["sourceScopeQuestionRef"]
        assert link["proofStanding"] == "NOT_ESTABLISHED"
        assert result["observationJoin"]["installedCurrentnessEstablished"] is False
        legacy = copy.deepcopy(base)
        legacy["observations"][0]["candidateProblemRef"] = row["problemRef"]
        old_link = M.join_observed_authorities(
            self.new, legacy
        )["observationJoin"]["candidateAssociations"][0]
        assert old_link["toProblemRef"] == row["problemRef"]
        assert old_link["sourceScopeQuestionRef"] is None

    def test_cross_cut_observation_or_unknown_question_never_gets_rebound(self):
        issue = self.source_issues(self.new)[("UNASSIGNED", "tools/repo/")]
        entry = {
            "authorityRef": "git:main-candidate",
            "subjectRef": "source/tools/repo",
            "observationKind": "STATIC_DYNAMIC_CONSUMER_CANDIDATE",
            "observationRevision": self.new_cut,
            "witnessRef": "job-12345678",
            "observedAt": "2026-10-28T08:00:00Z",
            "candidateProblemRef": issue["sourceScopeQuestionRef"],
            "observedFacts": {},
        }
        base = {"kind": "ordivon.external-authority-observations-r1",
                "subjectSourceCut": self.old_cut, "observations": [entry]}
        with self.assertRaisesRegex(ValueError, "SourceCut mismatch"):
            M.join_observed_authorities(self.new, base)
        base["subjectSourceCut"] = self.new_cut
        entry["candidateProblemRef"] = "problem:source-scope:" + "0" * 64
        with self.assertRaisesRegex(ValueError, "unscoped or unrecognized"):
            M.join_observed_authorities(self.new, base)


class TypedProblemRelationProjectionTests(unittest.TestCase):
    """Relation witnesses are exact-source candidates, never certified calls."""

    @classmethod
    def setUpClass(cls):
        cls.cut = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
        ).strip()
        cls.frontier = M.derived_problem_legos(M.classification(ROOT, cls.cut), repo=ROOT)
        cls.imports = M.static_python_import_frontier(ROOT, cls.cut)
        cls.view = M.source_problem_relation_projection(cls.frontier, cls.imports)

    def test_exact_index_and_source_evidence_are_lossless(self):
        v = self.view
        expected = self.imports["summary"]
        assert v["sourceCut"] == self.cut
        assert v["sourcePathCellIndex"] == self.frontier["sourcePathCellIndex"]
        assert v["summary"]["indexedSourcePaths"] == (
            self.frontier["summary"]["trackedPaths"]
        )
        assert v["summary"]["staticImportCandidateEdges"] == (
            expected["allStaticCandidateEdges"]
        )
        assert v["summary"]["dynamicSyntaxSites"] == (
            expected["allDynamicSyntaxSites"]
        )
        assert v["summary"]["unresolvedImportStatements"] == (
            expected["allUnresolvedImportStatements"]
        )
        assert v["summary"]["declaredPlanEdgesNotActualCalls"] == (
            self.frontier["summary"]["declaredPlanEdges"]
        )

    def test_every_import_edge_has_real_source_cells_without_claiming_calls(self):
        known = {row["sourceCellRef"] for row in self.frontier["sourceCells"]}
        for e in self.view["staticPythonImportCandidates"]:
            assert e["consumerCellRef"] in known
            assert e["providerCellRef"] in known
            assert e["consumerPath"] in self.view["sourcePathCellIndex"]
            assert e["providerPath"] in self.view["sourcePathCellIndex"]
            assert e["relation"] == "STATIC_PYTHON_IMPORT_CANDIDATE_NOT_RUNTIME_CALL"
            assert e["runtimeCallStanding"] == "UNKNOWN"
            assert e["effectStanding"] == "UNKNOWN"
            assert e["installedConsumerStanding"] == "UNKNOWN"
        assert self.view["semanticCallClosureEstablished"] is False
        assert self.view["impactClosureAdmissible"] is False
        assert self.view["deletionAuthorized"] is False
        assert self.view["proofReuseAdmissible"] is False

    def test_unresolved_imports_are_grouped_and_dynamic_providers_unresolved(self):
        v = self.view
        assert sum(x["count"] for x in v["unresolvedImportFacets"]) == (
            len(self.imports["unresolvedImportStatements"])
        )
        assert all(len(x["boundedWitnesses"]) <= 4 for x in v["unresolvedImportFacets"])
        assert all(x["standing"] == "UNRESOLVED_SYNTAX_NOT_A_MISSING_PROVIDER_PROOF"
                   for x in v["unresolvedImportFacets"])
        for row in v["dynamicSyntaxUnresolvedProviders"]:
            assert row["providerRef"] is None
            assert row["runtimeCallStanding"] == "UNKNOWN"
        assert v["summary"]["dynamicSyntaxSitesInProblemCells"] > 0

    def test_cross_plan_and_declarations_remain_noncall(self):
        v = self.view
        assert v["summary"]["unscopedPlanIdReuseQuestions"] == len(
            self.frontier["sameLocalIdAcrossPlansObservation"])
        assert all(e["runtimeCallStanding"] == "NOT_ESTABLISHED" for e in
                   v["declaredPlanRelationsNotRuntimeCalls"])
        assert len(v["reportedExternalCandidateAssociations"]) == 0

    def test_cross_cut_or_partial_ast_is_rejected(self):
        import copy
        ast = copy.deepcopy(self.imports)
        ast["sourceCut"] = "f" * 40
        with self.assertRaisesRegex(ValueError, "SourceCut mismatch"):
            M.source_problem_relation_projection(self.frontier, ast)
        ast = copy.deepcopy(self.imports)
        ast["focusPrefix"] = "services/"
        with self.assertRaisesRegex(ValueError, "unfiltered AST"):
            M.source_problem_relation_projection(self.frontier, ast)

    def test_unknown_consumer_git_path_fails_closed(self):
        import copy
        ast = copy.deepcopy(self.imports)
        assert ast["staticCandidateEdges"]
        ast["staticCandidateEdges"][0]["providerPath"] = "not/in/current/Git.py"
        with self.assertRaisesRegex(ValueError, "outside exact Git"):
            M.source_problem_relation_projection(self.frontier, ast)

    def test_false_plan_or_external_relation_promotion_is_rejected(self):
        import copy
        modified = copy.deepcopy(self.frontier)
        modified["declaredPlanEdgesNotActualCalls"][0]["runtimeCallStanding"] = "PASS"
        with self.assertRaisesRegex(ValueError, "claim runtime calls"):
            M.source_problem_relation_projection(modified, self.imports)
        modified = copy.deepcopy(self.frontier)
        modified["observationJoin"] = {"candidateAssociations": [{
            "relation": "EXECUTED_CALL",
            "proofStanding": "PROVEN",
        }]}
        with self.assertRaisesRegex(ValueError, "promoted to proof"):
            M.source_problem_relation_projection(modified, self.imports)

    def test_command_line_distinct_mode_and_summary(self):
        import json
        args = [
            "python3", str(ROOT / "tools/repo/exhaustive_coverage.py"),
            "--source-cut", self.cut,
        ]
        good = subprocess.run(
            args + ["--problem-legos", "--relation-evidence", "--summary"],
            cwd=ROOT, capture_output=True, text=True, timeout=35
        )
        assert good.returncode == 0, good.stderr
        v = json.loads(good.stdout)
        assert v["summary"]["staticImportCandidateEdges"] == len(
            self.imports["staticCandidateEdges"])
        assert "staticPythonImportCandidates" not in v
        for bad in (["--relation-evidence"], [
            "--problem-legos", "--relation-evidence", "--scope-census"
        ], [
            "--problem-legos", "--relation-evidence", "--use-proposal-cells"
        ]):
            p = subprocess.run(args + bad, cwd=ROOT,
                               capture_output=True, text=True, timeout=35)
            assert p.returncode != 0, bad

    def test_repeat_without_external_changes_is_deterministic(self):
        assert self.view == M.source_problem_relation_projection(
            self.frontier, self.imports
        )
