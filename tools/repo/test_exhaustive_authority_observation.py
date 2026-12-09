"""External authority observation joins without authority promotion."""

import pathlib
import subprocess
import unittest

from tools.repo import exhaustive_coverage as M

ROOT = pathlib.Path(__file__).resolve().parents[2]


class ExternalAuthorityObservationJoinTests(unittest.TestCase):
    """Cross-authority *candidate* links must not invent call or installed proof."""

    @classmethod
    def setUpClass(cls):
        cls.cut = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True
        ).strip()
        cls.frontier = M.derived_problem_legos(M.classification(ROOT, cls.cut), repo=ROOT)
        cls.sample_problem = cls.frontier["problemLegos"][0]["problemRef"]

    @classmethod
    def observation(cls, **updates):
        record = {
            "authorityRef": "git:root-abcd1234",
            "subjectRef": "independent-repo",
            "observationKind": "INDEPENDENT_GIT_SOURCE",
            "observationRevision": "a" * 40,
            "witnessRef": "job-12345678",
            "observedAt": "2026-10-28T06:48:00Z",
            "candidateProblemRef": cls.sample_problem,
            "observedFacts": {"trackedPaths": 200, "crossRepoLexicalCandidates": 3},
        }
        record.update(updates)
        return record

    @classmethod
    def envelope(cls, observations, **updates):
        blob = {
            "kind": "ordivon.external-authority-observations-r1",
            "subjectSourceCut": cls.cut,
            "observations": observations,
        }
        blob.update(updates)
        return blob

    def test_source_problem_and_external_identity_join_is_nonauthoritative(self):
        base = self.frontier
        before = dict(base)
        joined = M.join_observed_authorities(
            base, self.envelope([self.observation()])
        )
        assert joined["observationJoin"]["summary"]["reportedObservationSubjects"] == 1
        assert joined["observationJoin"]["summary"]["explicitCandidateAssociations"] == 1
        assert joined["observationJoin"]["proofReuseAdmissible"] is False
        assert joined["observationJoin"]["dynamicConsumerClosureEstablished"] is False
        assert joined["observationJoin"]["deletionAuthorized"] is False
        assert joined["observationJoin"]["observedSubjects"][0]["evidenceStanding"] == (
            "CALLER_REPORTED_NOT_AUTHORITY_REVERIFIED"
        )
        assert joined["observationJoin"]["candidateAssociations"][0]["relation"] == (
            "EXPLICIT_CANDIDATE_ASSOCIATION_NOT_AN_INVOKED_EDGE"
        )
        assert base == before

    def test_other_authority_same_local_subject_cannot_alias(self):
        original = self.observation(candidateProblemRef=None)
        peer = self.observation(
            authorityRef="non-git:root-bb22",
            observationKind="NON_GIT_DATA_INVENTORY",
            observationRevision="inventory-20261028",
            witnessRef="job-87654321",
            candidateProblemRef=None,
        )
        joined = M.join_observed_authorities(
            self.frontier, self.envelope([original, peer])
        )
        refs = [r["subjectRef"] for r in joined["observationJoin"]["observedSubjects"]]
        assert len(set(refs)) == 2
        assert joined["observationJoin"]["summary"]["unassociatedExternalSubjects"] == 2

    def test_source_revision_changes_evidence_not_stable_subject_identity(self):
        first = M.join_observed_authorities(
            self.frontier, self.envelope([self.observation()])
        )["observationJoin"]["observedSubjects"][0]
        second = M.join_observed_authorities(
            self.frontier, self.envelope([self.observation(
                observationRevision="b"*40,
                observedFacts={"trackedPaths": 201, "crossRepoLexicalCandidates": 3},
            )])
        )["observationJoin"]["observedSubjects"][0]
        assert first["subjectRef"] == second["subjectRef"]
        assert first["evidenceDigest"] != second["evidenceDigest"]
        assert second["installedSourceEquivalence"] == "UNKNOWN"

    def test_stale_source_cut_is_refused(self):
        with self.assertRaisesRegex(ValueError, "SourceCut mismatch"):
            M.join_observed_authorities(self.frontier, self.envelope(
                [self.observation()], subjectSourceCut="0"*40
            ))

    def test_short_id_is_never_promoted_to_scoped_plan_reference(self):
        with self.assertRaisesRegex(ValueError, "unscoped or unrecognized"):
            M.join_observed_authorities(self.frontier, self.envelope(
                [self.observation(candidateProblemRef="G01")]
            ))
        short_ids = self.frontier["sameLocalIdAcrossPlansObservation"]
        assert short_ids
        first_id = sorted(short_ids)[0]
        ref = "problem:unscoped-plan-id:" + first_id
        with self.assertRaisesRegex(ValueError, "syntax witness"):
            M.join_observed_authorities(self.frontier, self.envelope([
                self.observation(candidateProblemRef=ref)]))
        valid = M.join_observed_authorities(self.frontier, self.envelope([
            self.observation(observationKind="UNSCOPED_PLAN_LOOKUP_CANDIDATE",
                             candidateProblemRef=ref)]))
        assert not valid["observationJoin"]["unscopedShortIdQuestions"][0][
            "bareIdIsAnActualCollision"]

    def test_distinct_temporal_observations_preserve_identity_and_provenance(self):
        first = self.observation(
            observationRevision="a"*40, observedAt="2026-10-28T06:48:00Z",
            observedFacts={"trackedPaths": 200})
        second = self.observation(
            observationRevision="b"*40, observedAt="2026-10-28T06:49:00Z",
            witnessRef="job-87654321", observedFacts={"trackedPaths": 201})
        joined = M.join_observed_authorities(
            self.frontier, self.envelope([second, first])
        )["observationJoin"]
        reverse = M.join_observed_authorities(
            self.frontier, self.envelope([first, second])
        )["observationJoin"]
        assert joined == reverse
        records = joined["observedSubjects"]
        assert len(records) == 2
        assert len({record["subjectRef"] for record in records}) == 1
        assert len({record["authoritySubjectRef"] for record in records}) == 1
        assert len({record["observationRef"] for record in records}) == 2
        assert joined["summary"]["distinctObservedSubjects"] == 1
        assert joined["summary"]["reportedObservationSubjects"] == 2
        assert len(joined["candidateAssociations"]) == 2
        assert all(record["semanticConsumerStanding"] == "UNKNOWN" for record in records)
        assert not joined["proofReuseAdmissible"]
        assert not joined["deletionAuthorized"]

    def test_two_observation_kinds_keep_authority_subject_alias_without_physical_proof(self):
        first = self.observation(candidateProblemRef=None)
        second = self.observation(
            observationKind="ENVIRONMENT_EFFECT_OBSERVED",
            observationRevision="runtime-v2",
            candidateProblemRef=None,
        )
        joined = M.join_observed_authorities(
            self.frontier, self.envelope([first, second])
        )["observationJoin"]
        records = joined["observedSubjects"]
        assert len({r["subjectRef"] for r in records}) == 2
        assert len({r["authoritySubjectRef"] for r in records}) == 1
        assert all(r["authoritySubjectStanding"] ==
                   "CALLER_SCOPED_ALIAS_NOT_VERIFIED" for r in records)

    def test_duplicate_and_conflicting_observations_are_rejected(self):
        original = self.observation()
        with self.assertRaisesRegex(ValueError, "duplicate"):
            M.join_observed_authorities(
                self.frontier, self.envelope([original, original]))
        with self.assertRaisesRegex(ValueError, "conflicting"):
            M.join_observed_authorities(self.frontier, self.envelope([
                original, self.observation(
                    witnessRef="job-87654321",
                    observedFacts={"trackedPaths": 999}),
            ]))
        with self.assertRaisesRegex(ValueError, "exact scoped"):
            M.join_observed_authorities(self.frontier, self.envelope([
                {**original, "proofStatus": "PASS"}]))

    def test_bounds_and_invalid_authority_provenance_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "bounded list"):
            M.join_observed_authorities(
                self.frontier, self.envelope([self.observation()] * 513))
        with self.assertRaisesRegex(ValueError, "namespaced"):
            M.join_observed_authorities(self.frontier, self.envelope([
                self.observation(authorityRef="unscoped")]))
        with self.assertRaisesRegex(ValueError, "witness"):
            M.join_observed_authorities(self.frontier, self.envelope([
                self.observation(witnessRef="human-says-green")]))
        with self.assertRaisesRegex(ValueError, "bounded scalar"):
            M.join_observed_authorities(self.frontier, self.envelope([
                self.observation(observedFacts={"secret": {"nested": "not bounded"}})]))

    def test_external_observation_rejects_nonfinite_json_numbers(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=repr(value)):
                with self.assertRaisesRegex(ValueError, "finite bounded scalar"):
                    M.join_observed_authorities(self.frontier, self.envelope([
                        self.observation(observedFacts={"metric": value})
                    ]))
        accepted = M.join_observed_authorities(self.frontier, self.envelope([
            self.observation(observedFacts={"zero": 0, "finite": -1.25,
                                           "flag": False, "empty": None})
        ]))
        # This is genuinely strict JSON (no non-standard NaN/Infinity literals).
        import json
        json.loads(json.dumps(accepted, allow_nan=False),
                   parse_constant=lambda literal: self.fail(literal))

    def test_external_observation_requires_real_canonical_utc_instant(self):
        for instant in (
            "2026-19-39T29:59:59Z",
            "2026-02-29T12:00:00Z",
            "2026-10-28T08:61:00Z",
            "2026-10-28T08:20:60Z",
            "2026-10-28T08:20:00+00:00",
            "2026-10-28T8:20:00Z",
        ):
            with self.subTest(instant=instant):
                with self.assertRaisesRegex(ValueError, "UTC|timestamp"):
                    M.join_observed_authorities(self.frontier, self.envelope([
                        self.observation(observedAt=instant)
                    ]))
        valid = M.join_observed_authorities(self.frontier, self.envelope([
            self.observation(observedAt="2024-02-29T23:59:59Z")
        ]))
        self.assertEqual(valid["observationJoin"]["observedSubjects"][0]["observedAt"],
                         "2024-02-29T23:59:59Z")

    def test_cli_rejects_duplicate_json_keys_and_nonstandard_constants(self):
        import json
        import tempfile
        original = json.dumps(self.envelope([self.observation()]))
        cut_field = '"subjectSourceCut": "' + self.cut + '"'
        assert original.count(cut_field) == 1
        duplicate_cut = original.replace(
            cut_field,
            '"subjectSourceCut": "' + "0" * 40 + '", ' + cut_field, 1,
        )
        assert original.count('"trackedPaths": 200') == 1
        duplicate_fact = original.replace(
            '"trackedPaths": 200',
            '"trackedPaths": 0, "trackedPaths": 200', 1,
        )
        # The unknown root field is intentionally ignored by the join today;
        # raw ingress still cannot admit an invalid JSON number outside it.
        nonstandard_unknown = original.replace(
            '"kind": ', '"unknownMetadata": NaN, "kind": ', 1,
        )
        # Python's JSON parser treats this valid JSON numeric syntax as inf.
        # The existing parse_constant hook never sees overflowing exponents.
        overflow_unknown = original.replace(
            '"kind": ', '"unknownMetadata": 1e309, "kind": ', 1,
        )
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "reported.json"
            cmd = [
                "python3", str(ROOT / "tools/repo/exhaustive_coverage.py"),
                "--source-cut", self.cut, "--problem-legos", "--summary",
                "--authority-observations", str(path),
            ]
            for label, payload in (
                ("duplicate_source_cut", duplicate_cut),
                ("duplicate_nested_fact", duplicate_fact),
                ("nonstandard_ignored_constant", nonstandard_unknown),
                ("overflowing_ignored_float", overflow_unknown),
            ):
                with self.subTest(label=label):
                    path.write_text(payload, encoding="utf-8")
                    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True,
                                          text=True, timeout=30)
                    self.assertNotEqual(proc.returncode, 0, proc.stdout)
                    self.assertRegex(proc.stderr, "duplicate|non-standard|constant")
            path.write_text(original, encoding="utf-8")
            accepted = subprocess.run(cmd, cwd=ROOT, capture_output=True,
                                      text=True, timeout=30)
            self.assertEqual(accepted.returncode, 0, accepted.stderr)

    def test_cli_opt_in_and_summary(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            file = pathlib.Path(td) / "observations.json"
            file.write_text(json.dumps(self.envelope([self.observation()])), encoding="utf-8")
            proc = subprocess.run([
                "python3", str(ROOT/"tools/repo/exhaustive_coverage.py"),
                "--source-cut", self.cut,
                "--problem-legos", "--summary",
                "--authority-observations", str(file),
            ], cwd=ROOT, capture_output=True, text=True, timeout=20)
            assert proc.returncode == 0, proc.stderr
            payload = json.loads(proc.stdout)
            assert payload["observationJoin"]["summary"]["reportedObservationSubjects"] == 1
            assert "observedSubjects" not in payload["observationJoin"]
            invalid = subprocess.run([
                "python3", str(ROOT/"tools/repo/exhaustive_coverage.py"),
                "--source-cut", self.cut,
                "--authority-observations", str(file),
            ], cwd=ROOT, capture_output=True, text=True, timeout=12)
            assert invalid.returncode != 0

    def test_scope_census_and_observations_are_separate_surfaces(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            folder = pathlib.Path(td)
            evidence = folder / "reported.json"
            evidence.write_text(json.dumps(self.envelope([
                self.observation(candidateProblemRef=None)])), encoding="utf-8")
            proc = subprocess.run([
                "python3", str(ROOT / "tools/repo/exhaustive_coverage.py"),
                "--source-cut", self.cut,
                "--scope-census", "--non-git-root", f"test-data={folder}",
                "--authority-observations", str(evidence),
            ], cwd=ROOT, capture_output=True, text=True, timeout=12)
            assert proc.returncode != 0
            assert "scope census is separate" in proc.stderr
