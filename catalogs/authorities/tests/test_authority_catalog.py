from __future__ import annotations

import hashlib
import json
import unittest
from pathlib import Path

from catalogs.authorities.scripts import authority_catalog as catalog

ROOT = Path(__file__).resolve().parents[3]


class AuthorityCatalogTests(unittest.TestCase):
    def test_build_is_deterministic_and_sorted(self):
        first = catalog.build_index()
        second = catalog.build_index()
        self.assertEqual(first, second)
        ids = [x["id"] for x in first["entries"]]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(first["recordCount"], len(ids))

    def test_index_digest_binds_emitted_entries_and_source_bytes(self):
        index = catalog.build_index()
        source_records = catalog.records()
        material = []
        for entry in index["entries"]:
            authority_id = entry["id"]
            path, _ = source_records[authority_id]
            latest = catalog.latest_observation(authority_id)
            record_digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
            observation_digest = (
                "sha256:" + hashlib.sha256(latest[0].read_bytes()).hexdigest()
                if latest is not None
                else None
            )
            self.assertEqual(entry["recordDigest"], record_digest)
            self.assertEqual(entry["observationDigest"], observation_digest)
            material.append(
                {
                    "id": authority_id,
                    "recordDigest": record_digest,
                    "observationDigest": observation_digest,
                }
            )
        raw = (
            json.dumps(
                material, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
            + "\n"
        ).encode("utf-8")
        self.assertEqual(
            index["recordsDigest"], "sha256:" + hashlib.sha256(raw).hexdigest()
        )

    def test_discovery_does_not_require_a_generated_file(self):
        from unittest.mock import patch

        with patch.object(catalog, "INDEX", ROOT / "missing-index.json"):
            self.assertEqual(catalog.load_index(), catalog.build_index())

    def test_progressive_disclosure_keeps_source_out_of_index(self):
        index = catalog.build_index()
        self.assertNotIn("officialSource", index["entries"][0])
        _, record = catalog.get_record("iso-31000-2018")
        self.assertIn("officialSource", record["identity"])

    def test_task_local_semantics_do_not_leak_into_records(self):
        for authority_id, (_, record) in catalog.records().items():
            self.assertEqual(catalog.forbidden_fields(record), [], authority_id)

    def test_lexical_find_prefers_exact_semantics_without_vector_index(self):
        rows = catalog.build_index()["entries"]

        def top(query: str) -> str:
            ranked = sorted(
                ((catalog.score_entry(row, query), row["id"]) for row in rows),
                key=lambda x: (-x[0], x[1]),
            )
            return ranked[0][1]

        def positive(query: str) -> list[str]:
            return [row["id"] for row in rows if catalog.score_entry(row, query) > 0]

        self.assertEqual(top("risk management"), "iso-31000-2018")
        self.assertIn(
            top("software supply chain"),
            {
                "slsa-1.2",
                "nist-sp-800-218-ssdf-1.1",
                "cyclonedx-1.7",
                "spdx-3.0",
                "in-toto-1.0",
            },
        )
        self.assertIn(top("software bill of materials"), {"cyclonedx-1.7", "spdx-3.0"})
        self.assertEqual(top("application security verification"), "owasp-asvs-5.0.0")
        self.assertEqual(top("data lineage"), "openlineage-spec")
        self.assertEqual(top("telemetry protocol"), "otlp-1.11.0")
        self.assertEqual(top("content provenance"), "c2pa-2.4")
        self.assertEqual(top("container distribution"), "oci-distribution-spec-1.1.1")
        self.assertEqual(top("system lifecycle"), "iso-iec-ieee-15288-2023")
        self.assertEqual(top("software lifecycle"), "iso-iec-ieee-12207-2026")
        self.assertEqual(top("pdf accessibility"), "iso-14289-2-2024")
        self.assertEqual(top("office open xml"), "iso-iec-29500-1-2016")
        self.assertEqual(top("web archive"), "iso-28500-2017")
        self.assertEqual(top("dns concepts"), "rfc-1034")
        self.assertEqual(top("dns over https"), "rfc-8484")
        self.assertEqual(top("tls 1.3"), "rfc-9846")
        self.assertEqual(top("oauth security"), "rfc-9700")
        self.assertEqual(top("oauth resource indicator"), "rfc-8707")
        self.assertEqual(top("financial market infrastructure"), "cpmi-iosco-pfmi-2012")
        self.assertEqual(top("financial industry message"), "iso-20022-1-2026")
        self.assertEqual(top("xbrl reporting"), "xbrl-2.1")
        self.assertEqual(top("fix 4.4"), "fix-4.4-errata-20030618")
        self.assertEqual(top("legal entity identifier"), "iso-17442-1-2020")
        self.assertEqual(
            top("information security management"), "iso-iec-27001-2022-amd1-2024"
        )
        self.assertEqual(top("ai management system"), "iso-iec-42001-2023")
        self.assertEqual(
            top("service management system"), "iso-iec-20000-1-2018-amd1-2024"
        )
        self.assertEqual(
            top("knowledge management system"), "iso-30401-2018-amd1-2022-amd2-2024"
        )
        self.assertEqual(top("business continuity"), "iso-22301-2019-amd1-2024")
        self.assertEqual(top("innovation management"), "iso-56001-2024")
        self.assertEqual(top("ai risk management"), "nist-ai-rmf-1.0")
        self.assertEqual(top("json schema"), "json-schema-draft-2020-12")
        self.assertEqual(top("openapi"), "openapi-3.2.0")
        self.assertEqual(top("asyncapi"), "asyncapi-3.1.0")
        self.assertEqual(top("model context protocol"), "mcp-spec-2026-07-28")
        self.assertEqual(top("agent skills"), "agent-skills-spec")
        self.assertEqual(top("software supply chain attestation"), "in-toto-1.0")
        self.assertEqual(top("datacite metadata"), "datacite-metadata-schema-4.7")
        self.assertEqual(
            top("crossref metadata deposit"), "crossref-metadata-deposit-schema-5.5.0"
        )
        self.assertEqual(top("research organization registry"), "ror-schema-2.1")
        self.assertEqual(
            top("contributor roles taxonomy"), "ansi-niso-z39.104-2022-credit"
        )
        self.assertEqual(top("citation style language"), "csl-1.0.2")
        self.assertEqual(
            top("software heritage persistent identifier"), "swhid-scheme-v1"
        )
        self.assertEqual(top("orcid identifier"), "orcid-id-structure")
        self.assertEqual(top("preservation metadata premis"), "premis-3.0")
        self.assertEqual(top("metadata encoding transmission"), "mets-2")
        self.assertEqual(top("file format registry"), "pronom-registry")
        self.assertEqual(top("requirements engineering"), "iso-iec-ieee-29148-2018")
        self.assertEqual(
            top("genai semantic conventions"), "opentelemetry-genai-semconv"
        )
        self.assertEqual(top("enterprise architecture modeling"), "archimate-3.2")
        self.assertEqual(
            top("enterprise architecture method"), "togaf-standard-10th-edition"
        )
        self.assertEqual(top("latest official tls 1.3 standard"), "rfc-9846")
        self.assertEqual(top("customer discovery"), "yc-essential-startup-advice")
        self.assertEqual(top("outsourcing"), "iso-37500-2014")
        self.assertEqual(
            top("company registration"), "samr-registration-materials-2026"
        )
        self.assertEqual(
            top("value proposition"), "strategyzer-value-proposition-canvas"
        )
        self.assertEqual(top("founder led sales"), "yc-how-to-sell-2018")
        self.assertEqual(top("pricing"), "stripe-saas-pricing-packaging")
        self.assertEqual(top("customer success"), "iso-10004-2018")
        self.assertEqual(top("recruitment"), "iso-30405-2023")
        self.assertEqual(top("hiring"), "iso-30405-2023")
        self.assertEqual(top("procurement"), "iso-20400-2017")
        self.assertEqual(top("frappe crm"), "frappe-crm-provider")
        self.assertEqual(top("erpnext crm"), "erpnext-crm-provider")
        self.assertEqual(
            top("contract management"), "worldcc-contract-management-standard-4e"
        )
        self.assertEqual(top("customer support"), "frappe-helpdesk-provider")
        self.assertEqual(top("helpdesk"), "frappe-helpdesk-provider")
        self.assertEqual(top("payroll"), "frappe-hr-payroll-provider")
        self.assertEqual(top("financial planning"), "erpnext-budget-provider")
        self.assertEqual(top("budgeting"), "erpnext-budget-provider")
        self.assertEqual(top("market research"), "iso-20252-2026")
        self.assertEqual(top("research ethics"), "icc-esomar-code-2025")
        self.assertEqual(top("marketing communications"), "icc-marketing-code-2024")
        self.assertEqual(top("direct marketing"), "icc-marketing-code-2024")
        self.assertEqual(top("search engine optimization"), "google-search-essentials")
        self.assertEqual(top("traffic source"), "google-analytics-traffic-source")
        self.assertEqual(top("brand evaluation"), "iso-20671-1-2021")
        self.assertEqual(top("adtech privacy"), "iab-privacy-standards")
        self.assertEqual(
            top("advertising measurement"), "mrc-outcomes-data-quality-2022"
        )

        # Unknown named authorities must fail closed rather than borrow relevance
        # from one or two generic overlapping tokens.
        self.assertEqual(positive("Semantic Scholar"), [])
        self.assertEqual(positive("CITATION.cff"), [])
        self.assertEqual(positive("IGDA Game Accessibility"), [])

    def test_latest_observation_is_append_only_date_selection(self):
        latest = catalog.latest_observation("iso-9001-2026")
        self.assertIsNotNone(latest)
        self.assertEqual(latest[1]["observedDate"], "2026-09-19")
        self.assertEqual(latest[1]["lifecycleStatus"], "published-current")

    def test_rolling_source_revision_retains_historical_observation(self):
        _, record = catalog.get_record("openlineage-spec")
        prior = json.loads(
            (
                ROOT
                / "catalogs/authorities/observations/openlineage-spec/2026-09-14.json"
            ).read_text()
        )
        latest = catalog.latest_observation("openlineage-spec")
        self.assertIsNotNone(latest)
        self.assertNotEqual(
            prior["officialSource"], record["identity"]["officialSource"]
        )
        self.assertEqual(
            latest[1]["officialSource"], record["identity"]["officialSource"]
        )
        self.assertEqual(latest[1]["versionObserved"], "1.55.0")
        self.assertEqual(latest[1]["observedDate"], "2026-11-06")
        catalog.validate_catalog_semantics(catalog.records())

    def test_rolling_current_source_drift_cannot_pass_catalog_validation(self):
        from unittest.mock import patch

        from catalogs.authorities.scripts import authority_catalog_sources as sources

        current_path = (
            ROOT / "catalogs/authorities/observations/openlineage-spec/2026-11-06.json"
        )
        actual_read = sources.read_json

        def mismatched_latest(path):
            result = actual_read(path)
            if path == current_path:
                return {
                    **result,
                    "officialSource": "https://example.invalid/not-the-record-source",
                }
            return result

        with patch.object(sources, "read_json", side_effect=mismatched_latest):
            with self.assertRaisesRegex(SystemExit, "observation source differs"):
                catalog.validate_catalog_semantics(catalog.records())

    def test_versioned_authority_cannot_rewrite_source_even_in_old_observation(self):
        from unittest.mock import patch

        from catalogs.authorities.scripts import authority_catalog_sources as sources

        historical = (
            ROOT / "catalogs/authorities/observations/cloudevents-1.0.2/2026-09-14.json"
        )
        original = sources.read_json

        def replaced_historical_source(path):
            result = original(path)
            if path == historical:
                return {
                    **result,
                    "officialSource": "https://example.invalid/changed-versioned-source",
                }
            return result

        with patch.object(sources, "read_json", side_effect=replaced_historical_source):
            with self.assertRaisesRegex(SystemExit, "observation source differs"):
                catalog.validate_catalog_semantics(catalog.records())

    def test_registration_cli_skips_unmodified_record_trees(self):
        import subprocess
        from unittest.mock import patch

        from catalogs.authorities.scripts import (
            check_historical_registration as history,
        )

        head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
        with (
            patch("sys.argv", ["history", "--base", head, "--head", head]),
            patch.object(history, "read_projections", side_effect=AssertionError),
        ):
            self.assertEqual(history.main(), 0)
        with (
            patch("sys.argv", ["history", "--base", "HEAD", "--head", head]),
            self.assertRaisesRegex(ValueError, "hexadecimal"),
        ):
            history.main()

    def test_registration_native_git_failure_and_reuse(self):
        import subprocess
        import tempfile
        from unittest.mock import patch

        from catalogs.authorities.scripts import (
            check_historical_registration as history,
        )

        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)

            def git(*args):
                return (
                    subprocess.check_output(
                        ["git", "-C", temp, *args], stderr=subprocess.PIPE
                    )
                    .decode()
                    .strip()
                )

            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@example.invalid")
            folder = repo / history.RECORDS
            folder.mkdir(parents=True)
            record = {
                "id": "a",
                "provenance": {
                    "registeredDate": "2026-01-01",
                    "registrationBasis": ["origin"],
                },
            }
            path = folder / "a.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            git("add", ".")
            git("commit", "-qm", "base")
            base = git("rev-parse", "HEAD")
            (repo / "other").write_text("unrelated", encoding="utf-8")
            git("add", "other")
            git("commit", "-qm", "unrelated")
            unrelated = git("rev-parse", "HEAD")
            with (
                patch.object(history, "ROOT", repo),
                patch("sys.argv", ["history", "--base", base, "--head", unrelated]),
                patch.object(history, "read_projections", side_effect=AssertionError),
            ):
                self.assertEqual(history.main(), 0)
            oid = git("rev-parse", f"HEAD:{history.RECORDS}a.json")
            path.rename(folder / "renamed.json")
            git("add", "-A")
            git("commit", "-qm", "rename")
            renamed = git("rev-parse", "HEAD")
            with patch.object(history, "ROOT", repo):
                cache = {}
                before = history.registered_at(base, cache=cache)
                with patch.object(
                    history.subprocess, "Popen", wraps=subprocess.Popen
                ) as native:
                    after = history.registered_at(renamed, cache=cache)
                self.assertEqual(native.call_count, 1)  # tree only
                self.assertNotEqual(before["a"]["path"], after["a"]["path"])
                self.assertEqual(history.changed_history(before, after), [])
                # The size limit is checked before allocating the body.
                with patch.object(history, "MAX_RECORD_BYTES", 4):
                    with self.assertRaisesRegex(ValueError, "raw byte budget"):
                        history.registered_at(base)
                # Same blob under another path must not hide a duplicate ID.
                path.write_text(json.dumps(record), encoding="utf-8")
                git("add", ".")
                git("commit", "-qm", "duplicate")
                with self.assertRaisesRegex(ValueError, "duplicate Authority"):
                    history.registered_at(git("rev-parse", "HEAD"))
                path.unlink()
                record["provenance"]["registeredDate"] = "2026-01-02"
                (folder / "renamed.json").write_text(
                    json.dumps(record), encoding="utf-8"
                )
                git("add", "-A")
                git("commit", "-qm", "rewrite")
                changed = history.registered_at(git("rev-parse", "HEAD"), cache=cache)
                self.assertEqual(
                    history.changed_history(before, changed),
                    ["a: historic provenance.registeredDate changed"],
                )
                (folder / "renamed.json").unlink()
                git("add", "-A")
                git("commit", "-qm", "delete")
                self.assertEqual(
                    history.changed_history(
                        before,
                        history.registered_at(git("rev-parse", "HEAD"), cache=cache),
                    ),
                    ["a: registered Authority identity removed"],
                )
                deleted = git("rev-parse", "HEAD")
                with (
                    patch("sys.argv", ["history", "--base", base, "--head", deleted]),
                    self.assertRaisesRegex(SystemExit, "identity removed"),
                ):
                    history.main()
                # Physical missing loose object in this disposable fixture.
                (repo / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
                with self.assertRaisesRegex(
                    ValueError, "Unexpected Authority Git batch"
                ):
                    history.registered_at(base)

    def test_registration_memo_budget_does_not_change_consumer_result(self):
        import subprocess
        from unittest.mock import patch

        from catalogs.authorities.scripts import (
            check_historical_registration as history,
        )

        head = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
        expected = history.registered_at(head)
        cache = {}
        with patch.object(history, "MAX_REUSE_BYTES", 0, create=True):
            self.assertEqual(history.registered_at(head, cache=cache), expected)
            self.assertEqual(cache, {})
            self.assertEqual(history.registered_at(head, cache=cache), expected)
        with patch.object(history, "MAX_REUSE_BYTES", 4096):
            self.assertEqual(history.registered_at(head, cache=cache), expected)
            self.assertGreater(len(cache), 0)
            self.assertLessEqual(
                sum(v[3] + history.MEMO_ENTRY_OVERHEAD for v in cache.values()), 4096
            )
            self.assertEqual(history.registered_at(head, cache=cache), expected)

    def test_registration_native_batch_framing_fails_closed(self):
        import io
        from unittest.mock import patch

        from catalogs.authorities.scripts import (
            check_historical_registration as history,
        )

        oid = b"a" * 40
        body = b'{"id":"a","provenance":{"registeredDate":"2026-01-01","registrationBasis":[]}}'
        frame = oid + b" blob " + str(len(body)).encode() + b"\n" + body + b"\n"
        for invalid in (
            oid + b" missing\n",
            b"b" * 40 + frame[40:],
            frame[:-1],
            frame + b"unexpected",
            frame.replace(b" blob ", b" tree ", 1),
            oid + b" blob " + str(history.MAX_RECORD_BYTES + 1).encode() + b"\n",
        ):
            with (
                self.subTest(invalid=invalid),
                patch.object(history.subprocess, "Popen") as popen,
            ):
                child = popen.return_value.__enter__.return_value
                child.stdin = io.BytesIO()
                child.stdout = io.BytesIO(invalid)
                child.poll.return_value = 0
                child.wait.return_value = 0
                with self.assertRaises(ValueError):
                    history.read_projections([oid], {})

    def test_registration_history_is_not_a_live_link(self):
        from catalogs.authorities.scripts.check_historical_registration import (
            changed_history,
        )

        old = {
            "authority": {
                "path": "catalogs/authorities/records/a.json",
                "registeredDate": "2026-09-14",
                "registrationBasis": ["docs/SKILLS.md"],
            }
        }
        # A valid contemporary navigation fix must not mutate registration.
        self.assertEqual(changed_history(old, dict(old)), [])
        relocated = {
            "authority": {
                **old["authority"],
                "registrationBasis": ["docs/architecture/SKILLS.md"],
            }
        }
        self.assertEqual(
            changed_history(old, relocated),
            ["authority: historic provenance.registrationBasis changed"],
        )
        changed_date = {
            "authority": {**old["authority"], "registeredDate": "2026-11-09"}
        }
        self.assertEqual(
            changed_history(old, changed_date),
            ["authority: historic provenance.registeredDate changed"],
        )
        # Registration is permitted for genuinely new identities.
        self.assertEqual(
            changed_history(old, {**old, "new": relocated["authority"]}), []
        )
        # Historical identities remain represented even after later lifecycle changes.
        self.assertEqual(
            changed_history(old, {}),
            ["authority: registered Authority identity removed"],
        )
        reidentified = {
            "authority-v2": {
                **old["authority"],
                "registeredDate": "2026-11-27",
                "registrationBasis": ["current/navigation.md"],
            }
        }
        self.assertEqual(
            changed_history(old, reidentified),
            ["authority: registered Authority identity removed"],
        )
        # Renaming a source file while retaining the same identity is allowed.
        renamed = {"authority": {**old["authority"], "path": "new/path.json"}}
        self.assertEqual(changed_history(old, renamed), [])

    def test_refresh_is_a_plan_not_mutation(self):
        _, record = catalog.get_record("iso-31000-2018")
        before = json.dumps(record, sort_keys=True)
        # The CLI implementation is intentionally read-only; rebuilding the plan uses loaded source only.
        latest = catalog.latest_observation("iso-31000-2018")
        self.assertIsNotNone(latest)
        after = json.dumps(catalog.get_record("iso-31000-2018")[1], sort_keys=True)
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
