from __future__ import annotations

import hashlib
import itertools
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

DATA_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = DATA_ROOT.parents[1]

from ordivon_data.catalog import inspect_catalog, inspect_distribution


class CatalogProjectionTests(TestCase):
    def test_frozen_catalog_preserves_source_projection_without_promoting_truth(self):
        path = (
            REPO_ROOT
            / "studies/data-lifecycle/evidence/data-products-r2/federated-catalog.dcat.jsonld"
        )
        source = json.loads(path.read_text(encoding="utf-8"))
        result = inspect_catalog(path)
        expected = [
            (
                row["dct:identifier"], row["dcat:version"], row.get("odrl:hasPolicy"),
                [(port.get("@id"), port.get("dct:identifier"),
                  port.get("dcat:accessURL", {}).get("@id"))
                 for port in row.get("dcat:distribution", [])],
            )
            for row in source["dcat:dataset"]
        ]
        self.assertEqual(
            [(row["id"], row["version"], row["policy"],
              [(port["id"], port["declaredDigest"], port["uri"])
               for port in row["distributions"]])
             for row in result["products"]],
            expected,
        )
        self.assertTrue(expected)
        self.assertTrue(any(row[3] for row in expected))
        for product in result["products"]:
            for distribution in product["distributions"]:
                self.assertEqual(distribution["verification"], "NOT_CHECKED")
                self.assertNotIn("observedDigest", distribution)

    def test_valid_scoped_file_digest_is_verified_and_mismatch_is_falsified(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "data.json"
            source.write_bytes(b'{"observed":true}')
            correct = hashlib.sha256(source.read_bytes()).hexdigest()
            dist = {
                "@id": "urn:fixture:data",
                "dcat:accessURL": {"@id": source.as_uri()},
                "dct:identifier": "sha256:" + correct,
            }
            self.assertEqual(
                inspect_distribution(dist, (root,), True)["verification"], "VERIFIED"
            )
            source.write_bytes(b'{"observed":false}')
            self.assertEqual(
                inspect_distribution(dist, (root,), True)["verification"], "FALSIFIED"
            )

    def test_missing_and_external_files_remain_unknown(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            missing = {"dcat:accessURL": {"@id": (root / "missing.csv").as_uri()}}
            observed = inspect_distribution(missing, (root,), True)
            self.assertEqual(
                (observed["verification"], observed["reason"]),
                ("UNKNOWN", "local_file_unavailable"),
            )
            invalid = {
                "dcat:accessURL": {
                    "@id": "file://studies/experimental-episodes/evidence/corpus-r1/manifest.json"
                }
            }
            self.assertEqual(
                inspect_distribution(invalid, (root,), True)["reason"],
                "unsupported_uri_or_authority",
            )
            remote = {"dcat:accessURL": {"@id": "https://example.org/data.csv"}}
            self.assertEqual(
                inspect_distribution(remote, (root,), True)["verification"], "UNKNOWN"
            )
            offscope = {"dcat:accessURL": {"@id": (root / "elsewhere.csv").as_uri()}}
            self.assertEqual(
                inspect_distribution(offscope, (root.parent / "nope",), True)["reason"],
                "outside_explicit_scope",
            )

    def test_unobservable_distribution_is_unknown_not_catalog_failure(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "data.json"
            source.write_bytes(b"known")
            dist = {
                "dcat:accessURL": {"@id": source.as_uri()},
                "dct:identifier": "sha256:" + hashlib.sha256(b"known").hexdigest(),
            }
            for uri, reason in (
                ("file://[broken/path", "unsupported_uri_or_authority"),
                (root.as_uri() + "/%00", "unsupported_scoped_path"),
                (root.as_uri() + "/%FF", "invalid_local_file_path"),
            ):
                with self.subTest(uri=uri):
                    invalid = {**dist, "dcat:accessURL": {"@id": uri}}
                    result = inspect_distribution(invalid, (root,), True)
                    self.assertEqual(result["verification"], "UNKNOWN")
                    self.assertEqual(result["reason"], reason)
                    self.assertNotIn("observedDigest", result)
            for failure, reason in (
                (FileNotFoundError("vanished"), "local_file_unavailable"),
                (PermissionError("denied"), "local_file_unreadable"),
                (OSError("read failed"), "local_file_read_error"),
            ):
                with self.subTest(failure=type(failure).__name__):
                    with patch("ordivon_data.local_files.hashlib.file_digest", side_effect=failure):
                        result = inspect_distribution(dist, (root,), True)
                    self.assertEqual(result["verification"], "UNKNOWN")
                    self.assertEqual(result["reason"], reason)
                    self.assertNotIn("observedDigest", result)
            self.assertEqual(
                inspect_distribution(dist, (root,), True)["verification"], "VERIFIED"
            )

    def test_scoped_reader_rejects_symlink_directory_and_dotdot(self):
        with TemporaryDirectory() as tmp:
            outer = Path(tmp)
            root = outer / "owner"
            root.mkdir()
            elsewhere = outer / "elsewhere"
            elsewhere.mkdir()
            target = elsewhere / "file.json"
            target.write_bytes(b"untrusted")
            (root / "link").symlink_to(elsewhere, target_is_directory=True)
            expected = hashlib.sha256(b"untrusted").hexdigest()
            for uri, reason in (
                ((root / "link" / "file.json").as_uri(), "unsupported_scoped_path"),
                ((root / "link").as_uri(), "unsupported_scoped_path"),
                (root.as_uri(), "unsupported_scoped_path"),
                (root.as_uri() + "/../elsewhere/file.json", "unsupported_scoped_path"),
            ):
                result = inspect_distribution(
                    {
                        "dcat:accessURL": {"@id": uri},
                        "dct:identifier": "sha256:" + expected,
                    },
                    (root,),
                    True,
                )
                self.assertEqual(result["verification"], "UNKNOWN", uri)
                self.assertEqual(result["reason"], reason, uri)

    def test_nonregular_observation_does_not_leak_descriptors(self):
        """Reject non-files and release the native handle even on early exit."""
        if not Path("/proc/self/fd").is_dir():
            self.skipTest("requires native Linux descriptor accounting")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "directory").mkdir()
            os.mkfifo(root / "fifo")
            (root / "regular").write_bytes(b"valid")
            expected = hashlib.sha256(b"valid").hexdigest()
            before = len(os.listdir("/proc/self/fd"))
            for leaf in ("directory", "fifo"):
                dist = {
                    "dcat:accessURL": {"@id": (root / leaf).as_uri()},
                    "dct:identifier": "sha256:" + expected,
                }
                observations = [
                    inspect_distribution(dist, (root,), True)
                    for _ in range(16)
                ]
                self.assertEqual(len(os.listdir("/proc/self/fd")), before, leaf)
                for observed in observations:
                    self.assertEqual(observed["verification"], "UNKNOWN")
                    self.assertEqual(observed["reason"], "not_regular_file")
            dist = {
                "dcat:accessURL": {"@id": (root / "regular").as_uri()},
                "dct:identifier": "sha256:" + expected,
            }
            with patch("ordivon_data.local_files.os.fdopen", side_effect=OSError("wrapper failed")):
                observed = inspect_distribution(dist, (root,), True)
            self.assertEqual(observed["verification"], "UNKNOWN")
            self.assertEqual(observed["reason"], "local_file_read_error")
            self.assertEqual(len(os.listdir("/proc/self/fd")), before)
            self.assertEqual(inspect_distribution(dist, (root,), True)["verification"], "VERIFIED")
            self.assertEqual(len(os.listdir("/proc/self/fd")), before)

    def test_parent_directory_replacement_cannot_redirect_open(self):
        """The opened directory descriptor must win over a substituted symlink."""
        with TemporaryDirectory() as tmp:
            outer = Path(tmp)
            root = outer / "owner"
            root.mkdir()
            safe = root / "safe"
            safe.mkdir()
            original = b"owner bytes"
            (safe / "payload.json").write_bytes(original)
            attacker = outer / "attacker"
            attacker.mkdir()
            (attacker / "payload.json").write_bytes(b"replaced bytes")
            expected = hashlib.sha256(original).hexdigest()
            real_open = os.open
            switched = [False]

            def swap_before_final_open(file, flags, mode=0o777, *, dir_fd=None):
                if file == "payload.json" and dir_fd is not None and not switched[0]:
                    safe.rename(root / "retired-safe")
                    safe.symlink_to(attacker, target_is_directory=True)
                    switched[0] = True
                return real_open(file, flags, mode, dir_fd=dir_fd)

            with patch(
                "ordivon_data.local_files.os.open", side_effect=swap_before_final_open
            ):
                observed = inspect_distribution(
                    {
                        "dcat:accessURL": {"@id": (safe / "payload.json").as_uri()},
                        "dct:identifier": "sha256:" + expected,
                    },
                    (root,),
                    True,
                )
            self.assertTrue(switched[0])
            self.assertEqual(observed["verification"], "VERIFIED")
            self.assertEqual(observed["observedDigest"], "sha256:" + expected)
            # A fresh pathname lookup goes to the substituted attacker data;
            # the verified descriptor was pinned to the original owner inode.
            self.assertEqual((safe / "payload.json").read_bytes(), b"replaced bytes")

    def test_unbound_digest_does_not_hash_large_file(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = root / "payload.json"
            payload.write_bytes(b"valid owner payload")
            with patch(
                "ordivon_data.local_files.hashlib.file_digest",
                side_effect=AssertionError("unbound distribution must not hash bytes"),
            ):
                observed = inspect_distribution(
                    {"dcat:accessURL": {"@id": payload.as_uri()}},
                    (root,),
                    True,
                )
            self.assertEqual(observed["verification"], "UNKNOWN")
            self.assertEqual(observed["reason"], "sha256_not_bound")

    def test_no_descriptor_support_fails_closed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = root / "payload.json"
            payload.write_bytes(b"valid")
            with patch("ordivon_data.local_files._SCOPED_OPEN_SUPPORTED", False):
                observed = inspect_distribution(
                    {
                        "dcat:accessURL": {"@id": payload.as_uri()},
                        "dct:identifier": "sha256:"
                        + hashlib.sha256(b"valid").hexdigest(),
                    },
                    (root,),
                    True,
                )
            self.assertEqual(observed["verification"], "UNKNOWN")
            self.assertEqual(observed["reason"], "scoped_descriptor_unavailable")

    def test_in_place_mutation_is_not_admitted_as_verified(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "data.json"
            path.write_bytes(b"original")
            declared = hashlib.sha256(b"original").hexdigest()
            real_digest = hashlib.file_digest

            def mutate_while_hashing(stream, algorithm):
                path.write_bytes(b"modified payload")
                stream.seek(0)
                return real_digest(stream, algorithm)

            with patch(
                "ordivon_data.local_files.hashlib.file_digest",
                side_effect=mutate_while_hashing,
            ):
                observed = inspect_distribution(
                    {
                        "dcat:accessURL": {"@id": path.as_uri()},
                        "dct:identifier": "sha256:" + declared,
                    },
                    (root,),
                    True,
                )
            self.assertEqual(observed["verification"], "UNKNOWN")
            self.assertEqual(observed["reason"], "file_changed_during_read")

    def test_catalog_shape_admission_law(self):
        catalog_types = [("dcat:Catalog", True), ("dcat:Dataset", False)]
        dataset_types = [
            ("dcat:Dataset", True),
            (["odrl:Asset", "dcat:Dataset"], True),
            ("odrl:Asset", False),
        ]
        identifiers = [("product", True), ("", False), (0, False)]
        versions = [("v1", True), ("", False), (None, False)]
        distributions = [
            ([], True),
            ([{"@id": "urn:fixture:port"}], True),
            ([None], False),
            ({}, False),
        ]
        collection_modes = [("single", True), ("duplicate", False), ("object", False)]
        factors = (
            catalog_types, dataset_types, identifiers,
            versions, distributions, collection_modes,
        )
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            for choices in itertools.product(*factors):
                (kind, dtype, identity, version, ports, mode) = (
                    value for value, _ in choices
                )
                row = {
                    "@type": dtype, "dct:identifier": identity,
                    "dcat:version": version, "dcat:distribution": ports,
                }
                rows = (
                    [row] if mode == "single" else
                    [row, dict(row)] if mode == "duplicate" else row
                )
                path.write_text(
                    json.dumps({"@type": kind, "dcat:dataset": rows}),
                    encoding="utf-8",
                )
                with self.subTest(choices=choices):
                    if all(valid for _, valid in choices):
                        result = inspect_catalog(path)
                        self.assertEqual(
                            [(p["id"], p["version"]) for p in result["products"]],
                            [(identity, version)],
                        )
                        self.assertEqual(
                            [p["id"] for p in result["products"][0]["distributions"]],
                            [p.get("@id") for p in ports],
                        )
                    else:
                        with self.assertRaises((TypeError, ValueError)):
                            inspect_catalog(path)

            # Preserve the public error-type distinction for isolated faults.
            row = {"@type": "dcat:Dataset", "dct:identifier": "product",
                   "dcat:version": "v1", "dcat:distribution": []}
            for invalid, error in (
                ({"@type": "dcat:Dataset"}, ValueError),
                ({"@type": "dcat:Catalog", "dcat:dataset": [row, row]}, ValueError),
                ({"@type": "dcat:Catalog", "dcat:dataset": [
                    {**row, "dcat:distribution": [None]}]}, TypeError),
                ({"@type": "dcat:Catalog", "dcat:dataset": [
                    {k: v for k, v in row.items() if k != "dcat:version"}]}, ValueError),
            ):
                path.write_text(json.dumps(invalid), encoding="utf-8")
                with self.subTest(invalid=invalid), self.assertRaises(error):
                    inspect_catalog(path)

    def test_ambiguous_catalog_member_cannot_pass_integrity_gate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = root / "payload.json"
            payload.write_bytes(b"payload")
            row = {"@id": "urn:fixture:port",
                   "dcat:accessURL": {"@id": payload.as_uri()},
                   "dct:identifier": "sha256:" + hashlib.sha256(payload.read_bytes()).hexdigest()}
            valid = json.dumps({"@type": "dcat:Catalog", "dcat:dataset": [
                {"@type": "dcat:Dataset", "dct:identifier": "fixture",
                 "dcat:version": "v1", "dcat:distribution": [row]}]})
            cases = [
                valid.replace('{', '{"dcat:dataset":[],', 1),
                valid.replace('"dct:identifier": "fixture"',
                              '"dct:identifier":"wrong","dct:identifier":"fixture"', 1),
                valid.replace('"@id": "urn:fixture:port"',
                              '"@id":"urn:wrong","@id":"urn:fixture:port"', 1),
                valid.replace('{', '{"unused":Infinity,', 1),
                valid.replace('{', '{"unused":-1e9999,', 1),
            ]
            path = root / "catalog.json"
            for index, text in enumerate(cases):
                with self.subTest(index=index):
                    self.assertNotEqual(text, valid)
                    path.write_text(text)
                    with self.assertRaisesRegex(ValueError, "duplicate JSON member|non-finite JSON number"):
                        inspect_catalog(path, verify_local=True, allowed_roots=(root,))
                    result = subprocess.run(
                        [sys.executable, "-I", "-m", "ordivon_data.inspection_cli", "--repo-root", str(DATA_ROOT.parents[1]),
                         "--catalog", str(path), "--allow-root", str(root),
                         "--verify-local", "--require-verified"],
                        capture_output=True, text=True, check=False, timeout=10,
                    )
                    self.assertEqual(result.returncode, 2, result.stdout)
            path.write_text(valid)
            self.assertEqual(inspect_catalog(path, verify_local=True, allowed_roots=(root,))[
                "products"][0]["distributions"][0]["verification"], "VERIFIED")

    def test_duplicate_distribution_identity_cannot_pass_global_gate(self):
        """Equal payload is not evidence that distinct declarations are unique."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "sample.json"
            source.write_bytes(b"same payload")
            row = {
                "@id": "urn:fixture:port",
                "dcat:accessURL": {"@id": source.as_uri()},
                "dct:identifier": "sha256:" + hashlib.sha256(source.read_bytes()).hexdigest(),
            }
            dataset = {
                "@type": "dcat:Dataset", "dct:identifier": "fixture",
                "dcat:version": "v1", "dcat:distribution": [row, dict(row)],
            }
            path = root / "catalog.json"
            def write():
                path.write_text(json.dumps({"@type": "dcat:Catalog", "dcat:dataset": [dataset]}))
            write()
            with self.assertRaisesRegex(ValueError, "duplicate distribution identity"):
                inspect_catalog(path, verify_local=True, allowed_roots=(root,))
            result = subprocess.run(
                [sys.executable, "-I", "-m", "ordivon_data.inspection_cli", "--repo-root", str(DATA_ROOT.parents[1]),
                 "--catalog", str(path), "--allow-root", str(root), "--verify-local",
                 "--require-verified"], capture_output=True, text=True, check=False, timeout=10,
            )
            self.assertEqual(result.returncode, 2, result.stdout)
            # Distinct logical ports may legitimately refer to the same bytes.
            dataset["dcat:distribution"][1]["@id"] = "urn:fixture:another-port"
            write()
            observed = inspect_catalog(path, verify_local=True, allowed_roots=(root,))
            self.assertEqual([d["verification"] for d in observed["products"][0]["distributions"]],
                             ["VERIFIED", "VERIFIED"])

    def test_cli_integrity_gate_distinguishes_unknown_from_verified(self):
        """CLI process success does not certify an unverified distribution."""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / "sample.json"
            data.write_bytes(b'{"observed":true}')
            digest = hashlib.sha256(data.read_bytes()).hexdigest()
            catalog = root / "catalog.json"
            catalog.write_text(
                json.dumps(
                    {
                        "@type": "dcat:Catalog",
                        "dcat:dataset": [
                            {
                                "@type": "dcat:Dataset",
                                "dct:identifier": "urn:example:verified",
                                "dcat:version": "v1",
                                "dcat:distribution": [
                                    {
                                        "dcat:accessURL": {"@id": data.as_uri()},
                                        "dct:identifier": "sha256:" + digest,
                                    }
                                ],
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            def invoke(*options: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [sys.executable, "-I", "-m", "ordivon_data.inspection_cli", "--repo-root", str(DATA_ROOT.parents[1]), "--catalog", str(catalog), *options],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=15,
                )

            gate = ("--verify-local", "--allow-root", str(root), "--require-verified")
            accepted = invoke(*gate)
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            summary = json.loads(accepted.stdout)["inspection"]
            self.assertEqual(summary["integrityGate"], "PASS")
            self.assertEqual(summary["verifiedCount"], 1)

            # A malformed sibling is observable as UNKNOWN without destroying
            # the exact selected port's independent admission.
            document = json.loads(catalog.read_text(encoding="utf-8"))
            distributions = document["dcat:dataset"][0]["dcat:distribution"]
            distributions[0]["@id"] = "urn:fixture:known"
            distributions.append(
                {
                    "@id": "urn:fixture:unobservable",
                    "dcat:accessURL": {"@id": "file://[broken/path"},
                    "dct:identifier": "sha256:" + digest,
                }
            )
            catalog.write_text(json.dumps(document), encoding="utf-8")
            whole = invoke(*gate)
            self.assertEqual(whole.returncode, 3, whole.stderr)
            report = json.loads(whole.stdout)["inspection"]
            self.assertEqual(report["unknownCount"], 1)
            selected = invoke(
                "--verify-local", "--allow-root", str(root), "--require-port",
                "urn:example:verified", "v1", "urn:fixture:known",
            )
            self.assertEqual(selected.returncode, 0, selected.stderr)
            report = json.loads(selected.stdout)["inspection"]
            self.assertEqual(report["selectedPortIntegrityGate"], "PASS")
            self.assertEqual(report["integrityGate"], "NOT_ESTABLISHED")
            self.assertEqual(report["selectedPorts"][0]["reason"], "digest_match")

            for product, version, port, reason in (
                ("absent", "v1", "urn:fixture:known", "product_not_in_catalog"),
                ("urn:example:verified", "v2", "urn:fixture:known", "version_not_in_catalog"),
                ("urn:example:verified", "v1", "absent", "distribution_not_in_catalog"),
                ("urn:example:verified", "v1", "urn:fixture:unobservable", "unsupported_uri_or_authority"),
            ):
                with self.subTest(reason=reason):
                    rejected = invoke(
                        "--verify-local", "--allow-root", str(root), "--require-port",
                        product, version, port,
                    )
                    self.assertEqual(rejected.returncode, 3, rejected.stderr)
                    row = json.loads(rejected.stdout)["inspection"]["selectedPorts"][0]
                    self.assertEqual(row["verification"], "UNKNOWN")
                    self.assertEqual(row["reason"], reason)
            distributions[1]["dcat:accessURL"] = {"@id": data.as_uri()}
            catalog.write_text(json.dumps(document), encoding="utf-8")
            recovered = invoke(
                "--verify-local", "--allow-root", str(root), "--require-port",
                "urn:example:verified", "v1", "urn:fixture:unobservable",
            )
            self.assertEqual(recovered.returncode, 0, recovered.stderr)
            self.assertEqual(json.loads(recovered.stdout)["inspection"]["selectedPorts"][0]["reason"], "digest_match")
            distributions.pop()
            catalog.write_text(json.dumps(document), encoding="utf-8")

            data.write_bytes(b'{"observed":false}')
            corrupted = invoke(*gate)
            self.assertEqual(corrupted.returncode, 2, corrupted.stderr)
            self.assertEqual(
                json.loads(corrupted.stdout)["inspection"]["falsifiedCount"], 1
            )

            data.unlink()
            missing = invoke(*gate)
            self.assertEqual(missing.returncode, 3, missing.stderr)
            self.assertEqual(
                json.loads(missing.stdout)["inspection"]["unknownCount"], 1
            )
            discovery_only = invoke("--require-verified")
            self.assertEqual(discovery_only.returncode, 2)
            self.assertIn("requires --verify-local", discovery_only.stderr)
