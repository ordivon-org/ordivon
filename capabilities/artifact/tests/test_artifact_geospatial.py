import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

import pytest

from artifact_verification.tool_identity import assess_native_tool_paths

pytestmark = pytest.mark.integration

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location('artifact_geospatial',ROOT/'scripts/artifact_geospatial.py')
MODULE=importlib.util.module_from_spec(SPEC); assert SPEC.loader is not None; SPEC.loader.exec_module(MODULE)
BASE=ROOT/'artifact-delivery/shadow-contracts/geospatial-geopackage-point-smoke-r1.json'
OGR2OGR=Path('/usr/bin/ogr2ogr')
SQLITE=Path('/opt/ordivon/external/sqlite/3.53.4-1/sqlite3')


def build_gpkg(root: Path, rows=None) -> Path:
    rows=rows or [
      {'code':1,'name':'alpha','score':1.25,'xy':[117.2272,31.8206]},
      {'code':2,'name':'beta','score':None,'xy':[118.4331,31.3525]},
      {'code':3,'name':'gamma','score':-4.5,'xy':[116.9841,31.7535]},
    ]
    gj={'type':'FeatureCollection','features':[{'type':'Feature','properties':{'code':r['code'],'name':r['name'],'score':r['score']},'geometry':{'type':'Point','coordinates':r['xy']}} for r in rows]}
    src=root/'places.geojson'; dst=root/'places.gpkg'; src.write_text(json.dumps(gj))
    p=subprocess.run([str(OGR2OGR),'-f','GPKG',str(dst),str(src),'-nln','places','-a_srs','EPSG:4326','-dsco','VERSION=1.4','-lco','GEOMETRY_NAME=geom'],text=True,capture_output=True)
    if p.returncode: raise RuntimeError(p.stdout+p.stderr)
    return dst


class ArtifactGeospatialTests(unittest.TestCase):
    def require_tools(self):
        for p in (MODULE.GDAL,MODULE.SQLITE,MODULE.OGRINFO,MODULE.OGR2OGR):
            if not p.is_file(): self.skipTest(f'required mature external tool unavailable: {p}')

    def test_frozen_sqlite_binding_matches(self):
        # SQLite's exact frozen carrier is intentional; the host GDAL package
        # can roll independently of the historical qualification snapshot.
        import hashlib

        binding = json.loads(
            (ROOT / "artifact-delivery/shadow-bindings/geospatial-geopackage-point-local-r1.json")
            .read_text()
        )
        binary = Path("/opt/ordivon/external/sqlite/3.53.4-1/rootfs/usr/bin/sqlite3")
        if not binary.is_file():
            self.skipTest("frozen SQLite carrier unavailable")
        self.assertEqual(
            hashlib.sha256(binary.read_bytes()).hexdigest(),
            binding["bindings"]["sqliteContainer"]["binarySha256"],
        )

    def test_geopackage_point_contract_passes(self):
        self.require_tools()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); gpkg=build_gpkg(root)
            value=MODULE.verify_geopackage(gpkg,BASE,root/'evidence')
            self.assertEqual(value['status'],'PASS',value)
            self.assertEqual(value['ogcConformance']['status'],'PASS')
            self.assertTrue(value['attributeCrossView']['exactMatch'])
            self.assertEqual(value['featureBounds']['featureCount'],3)
            # Qualify the current declared provider paths, not historical host hashes.
            self.assertEqual(set(value["tools"]), {"gdal", "sqlite", "ogrinfo", "ogr2ogr"})
            assessment = assess_native_tool_paths(value)
            self.assertEqual(assessment["status"], "OBSERVED_POSTRUN_CONSISTENT", assessment)
            self.assertFalse(assessment["dependenciesComplete"])
            for name in value["tools"]:
                with self.subTest(tool=name):
                    tampered = {key: dict(fact) for key, fact in value["tools"].items()}
                    tampered[name]["sha256"] = "0" * 64
                    self.assertTrue(assess_native_tool_paths({"tools": tampered})["rejected"])

    def test_sqlite_json_distinguishes_empty_rows_from_query_failure(self):
        if not MODULE.SQLITE.is_file():
            self.skipTest("required SQLite unavailable")
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "empty.sqlite"
            subprocess.run([str(MODULE.SQLITE), str(db),
                            "CREATE TABLE items(id INTEGER);"], check=True)
            rc, rows, _ = MODULE.sqlite_json(db, "SELECT * FROM items;")
            self.assertEqual((rc, rows), (0, []))
            rc, rows, _ = MODULE.sqlite_json(db, "SELECT count(*) AS n FROM items;")
            self.assertEqual((rc, rows), (0, [{"n": 0}]))
            rc, rows, _ = MODULE.sqlite_json(db, "SELECT * FROM missing;")
            self.assertNotEqual(rc, 0)
            self.assertIsNone(rows)

    def test_empty_geopackage_satisfies_zero_feature_contract(self):
        self.require_tools()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = build_gpkg(root)
            gpkg = root / "empty.gpkg"
            subprocess.run(
                [str(OGR2OGR), "-f", "GPKG", str(gpkg), str(source), "places",
                 "-where", "code < 0", "-dsco", "VERSION=1.4",
                 "-lco", "GEOMETRY_NAME=geom"],
                check=True, capture_output=True, text=True,
            )
            contract = json.loads(BASE.read_text())
            contract["layer"].update(minimumFeatures=0, maximumFeatures=0)
            contract_path = root / "zero.json"
            contract_path.write_text(json.dumps(contract))
            value = MODULE.verify_geopackage(gpkg, contract_path, root / "evidence")
            self.assertEqual(value["status"], "PASS", value)
            self.assertEqual(value["featureBounds"]["featureCount"], 0)
            self.assertTrue(value["attributeCrossView"]["exactMatch"])
            self.assertEqual(value["attributeCrossView"]["rowCount"], 0)

    def test_projection_failure_is_not_empty_success(self):
        from unittest.mock import patch

        self.require_tools()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = build_gpkg(root)
            gpkg = root / "empty.gpkg"
            subprocess.run(
                [str(OGR2OGR), "-f", "GPKG", str(gpkg), str(source), "places",
                 "-where", "code < 0", "-dsco", "VERSION=1.4",
                 "-lco", "GEOMETRY_NAME=geom"],
                check=True, capture_output=True, text=True,
            )
            contract = json.loads(BASE.read_text())
            contract["layer"].update(minimumFeatures=0, maximumFeatures=0)
            contract_path = root / "zero.json"
            contract_path.write_text(json.dumps(contract))
            native_run = MODULE.run
            for mode in ("sqlite_failed", "ogr_failed", "ogr_missing_features", "both_truncated", "count_failed", "count_malformed"):
                with self.subTest(mode=mode):
                    def observe(argv, **kwargs):
                        is_rows = argv[0] == str(MODULE.SQLITE) and "ORDER BY" in argv[-1] and 'FROM "places"' in argv[-1]
                        is_ogr = argv[0] == str(MODULE.OGR2OGR) and "/vsistdout/" in argv
                        is_count = argv[0] == str(MODULE.SQLITE) and "COUNT(*) AS feature_count" in argv[-1]
                        if is_count and mode == "count_failed":
                            return subprocess.CompletedProcess(argv, 1, "", "test count failure")
                        if is_count and mode == "count_malformed":
                            return subprocess.CompletedProcess(argv, 0, '[{"unexpected": 0}]', "")
                        if is_rows and mode == "sqlite_failed":
                            return subprocess.CompletedProcess(argv, 1, "", "test read failure")
                        if is_ogr and mode == "ogr_failed":
                            return subprocess.CompletedProcess(argv, 1, "", "test export failure")
                        if is_ogr and mode == "ogr_missing_features":
                            return subprocess.CompletedProcess(argv, 0, '{"type":"FeatureCollection"}', "")
                        if mode == "both_truncated":
                            if is_rows:
                                return subprocess.CompletedProcess(argv, 0, "[]", "")
                            if is_ogr:
                                return subprocess.CompletedProcess(argv, 0, '{"type":"FeatureCollection","features":[]}', "")
                        return native_run(argv, **kwargs)
                    with patch.object(MODULE, "run", side_effect=observe):
                        value = MODULE.verify_geopackage(
                            source if mode == "both_truncated" else gpkg,
                            BASE if mode == "both_truncated" else contract_path,
                            root / mode,
                        )
                    self.assertEqual(value["status"], "FAIL", value)
                    self.assertEqual(value["attributeCrossView"]["status"], "FAIL", value)
                    self.assertNotEqual(value["attributeCrossView"].get("exactMatch"), True)
                    if mode in ("sqlite_failed", "both_truncated", "count_failed", "count_malformed"):
                        self.assertEqual(value["keyIntegrity"]["status"], "FAIL", value)
                    if mode.startswith("count_"):
                        self.assertEqual(value["featureBounds"]["status"], "FAIL", value)
                        self.assertEqual(value["nativeMetadata"]["status"], "FAIL", value)

    def test_boolean_projection_has_exact_typed_domain(self):
        values = [None, False, True, 0, 1, -1, 2, 0.0, 1.0, "0", "1", "true", "invalid"]
        for sqlite in (False, True):
            for nullable in (False, True):
                fields = [{"name": "flag", "type": "boolean", "nullable": nullable},
                          {"name": "other", "type": "integer", "nullable": False}]
                admitted = {(int, 0), (int, 1)} if sqlite else {(bool, False), (bool, True)}
                if nullable:
                    admitted.add((type(None), None))
                for value in values:
                    with self.subTest(sqlite=sqlite, nullable=nullable, value=repr(value)):
                        rows = [{"flag": value, "other": 1}]
                        if (type(value), value) not in admitted:
                            with self.assertRaises(ValueError):
                                MODULE.logical_boolean_rows(rows, fields, sqlite=sqlite)
                        else:
                            result = MODULE.logical_boolean_rows(rows, fields, sqlite=sqlite)
                            self.assertIs(result[0]["flag"], None if value is None else bool(value))
                            self.assertIs(type(result[0]["other"]), int)
                        self.assertIs(type(rows[0]["flag"]), type(value))
                        self.assertEqual(rows[0]["flag"], value)

    def test_boolean_contract_accepts_native_encodings_without_coercing_invalid_values(self):
        self.require_tools()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            features = [
                {"type": "Feature", "properties": {"code": i, "flag": flag},
                 "geometry": {"type": "Point", "coordinates": [117 + i / 10, 31]}}
                for i, flag in [(1, True), (2, False), (3, None)]
            ]
            src, gpkg = root / "boolean.geojson", root / "boolean.gpkg"
            src.write_text(json.dumps({"type": "FeatureCollection", "features": features}))
            subprocess.run(
                [str(OGR2OGR), "-f", "GPKG", str(gpkg), str(src),
                 "-nln", "places", "-a_srs", "EPSG:4326",
                 "-dsco", "VERSION=1.4", "-lco", "GEOMETRY_NAME=geom",
                 "-lco", "SPATIAL_INDEX=NO"],
                check=True, capture_output=True, text=True,
            )
            contract = json.loads(BASE.read_text())
            contract["layer"]["fields"] = [
                {"name": "code", "type": "integer", "nullable": True},
                {"name": "flag", "type": "boolean", "nullable": True},
            ]
            contract_path = root / "boolean.json"
            contract_path.write_text(json.dumps(contract))
            evidence = root / "valid"
            result = MODULE.verify_geopackage(gpkg, contract_path, evidence)
            self.assertEqual(result["status"], "PASS", result)
            self.assertTrue(result["attributeCrossView"]["exactMatch"])
            self.assertEqual(result["attributeCrossView"]["rowCount"], 3)
            sqlite_rows = json.loads((evidence / "sqlite-attributes.json").read_text())
            self.assertIs(type(sqlite_rows[0]["flag"]), int)
            self.assertEqual([row["flag"] for row in sqlite_rows], [1, 0, None])
            ogr = json.loads((evidence / "ogr-features.geojson").read_text())
            self.assertIs(ogr["features"][0]["properties"]["flag"], True)
            self.assertIs(ogr["features"][1]["properties"]["flag"], False)
            for invalid in ("2", "-1", "'invalid'"):
                with self.subTest(invalid=invalid):
                    subprocess.run(
                        [str(SQLITE), str(gpkg),
                         f"UPDATE places SET flag={invalid} WHERE code=1;"],
                        check=True, capture_output=True, text=True,
                    )
                    bad = MODULE.verify_geopackage(gpkg, contract_path, root / "invalid")
                    self.assertEqual(bad["status"], "FAIL", bad)
                    self.assertEqual(bad["attributeCrossView"]["status"], "FAIL", bad)
                    self.assertTrue(
                        any("invalid SQLite boolean" in reason for reason in bad["failures"]),
                        bad,
                    )

    def test_sqlite_validity_does_not_launder_bad_geopackage_application_id(self):
        self.require_tools()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); gpkg=build_gpkg(root)
            p=subprocess.run([str(SQLITE),str(gpkg),'PRAGMA application_id=0;'],text=True,capture_output=True); self.assertEqual(p.returncode,0,p.stderr)
            p=subprocess.run([str(SQLITE),str(gpkg),'PRAGMA integrity_check;'],text=True,capture_output=True); self.assertEqual(p.stdout.strip(),'ok')
            value=MODULE.verify_geopackage(gpkg,BASE,root/'evidence')
            self.assertEqual(value['status'],'FAIL')
            self.assertEqual(value['sqliteContainer']['status'],'FAIL')
            self.assertEqual(value['ogcConformance']['status'],'FAIL')

    def test_valid_geopackage_does_not_launder_wrong_crs_contract(self):
        self.require_tools()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); gpkg=build_gpkg(root); contract=root/'contract.json'
            c=json.loads(BASE.read_text()); c['layer']['geometry']['srs']['code']=3857; contract.write_text(json.dumps(c))
            value=MODULE.verify_geopackage(gpkg,contract,root/'evidence')
            self.assertEqual(value['status'],'FAIL')
            self.assertEqual(value['ogcConformance']['status'],'PASS')
            self.assertTrue(any('CRS' in x or 'srs' in x for x in value['failures']),value)

    def test_valid_geopackage_does_not_launder_wrong_geometry_contract(self):
        self.require_tools()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); gpkg=build_gpkg(root); contract=root/'contract.json'
            # schema itself restricts R1 to POINT; verify rejection occurs before evidence promotion.
            c=json.loads(BASE.read_text()); c['layer']['geometry']['type']='LINESTRING'; contract.write_text(json.dumps(c))
            value=MODULE.verify_geopackage(gpkg,contract,root/'evidence')
            self.assertEqual(value['status'],'FAIL')
            self.assertTrue(any('geospatial contract schema invalid' in x for x in value['failures']))
            self.assertNotIn('ogcConformance',value)

    def test_duplicate_logical_primary_key_fails_after_conformance(self):
        self.require_tools()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); rows=[
              {'code':1,'name':'alpha','score':1.0,'xy':[117.0,31.0]},
              {'code':1,'name':'other','score':2.0,'xy':[118.0,32.0]},
            ]; gpkg=build_gpkg(root,rows)
            value=MODULE.verify_geopackage(gpkg,BASE,root/'evidence')
            self.assertEqual(value['status'],'FAIL')
            self.assertEqual(value['ogcConformance']['status'],'PASS')
            self.assertIn('declared logical primary key is not unique',value['failures'])

    def test_contract_primary_key_must_reference_attribute(self):
        self.require_tools()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); gpkg=build_gpkg(root); contract=root/'contract.json'
            c=json.loads(BASE.read_text()); c['primaryKey']=['missing']; contract.write_text(json.dumps(c))
            value=MODULE.verify_geopackage(gpkg,contract,root/'evidence')
            self.assertEqual(value['status'],'FAIL')
            self.assertIn('primaryKey references undeclared attribute field(s): missing',value['failures'])
            self.assertNotIn('ogcConformance',value)

if __name__=='__main__': unittest.main()
