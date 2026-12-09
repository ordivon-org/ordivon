from __future__ import annotations

import json
import statistics
import unittest
from unittest.mock import patch

from ordivon_studio.observatory_analysis import (
    analyze_snapshot,
    build_matched_pairs,
    paired_feature_contrasts,
    title_features,
)
from ordivon_studio.observatory_apple_music import collect_apple_music
from ordivon_studio.observatory_contracts import _canonical_digest
from ordivon_studio.observatory_guardian import collect_guardian
from ordivon_studio.observatory_hacker_news import collect_hacker_news
from ordivon_studio.observatory_source import CAPABILITIES


class CulturalObservatoryTest(unittest.TestCase):
    def test_capabilities_keep_live_and_credentialed_sources_distinct(self) -> None:
        statuses = {(item.provider, item.status) for item in CAPABILITIES}
        self.assertIn(("hacker-news", "live"), statuses)
        self.assertIn(("youtube", "capability-only"), statuses)
        self.assertIn(("douyin", "capability-only"), statuses)
        self.assertTrue(all("byte" in item.byte_policy.lower() or "metadata" in item.byte_policy.lower() or "reference" in item.byte_policy.lower() or "aggregated" in item.byte_policy.lower() for item in CAPABILITIES))

    def test_hacker_news_separates_ranked_candidates_from_new_controls(self) -> None:
        values = {
            "https://hacker-news.firebaseio.com/v0/topstories.json": [1, 2],
            "https://hacker-news.firebaseio.com/v0/newstories.json": [2, 3, 4],
            "https://hacker-news.firebaseio.com/v0/item/1.json": {"id": 1, "type": "story", "title": "Ranked: one", "time": 100, "score": 90, "descendants": 12, "url": "https://example.com/a"},
            "https://hacker-news.firebaseio.com/v0/item/2.json": {"id": 2, "type": "story", "title": "Ranked two", "time": 101, "score": 70, "descendants": 8, "url": "https://example.org/b"},
            "https://hacker-news.firebaseio.com/v0/item/3.json": {"id": 3, "type": "story", "title": "Fresh control", "time": 102, "score": 1, "descendants": 0, "url": "https://example.com/c"},
            "https://hacker-news.firebaseio.com/v0/item/4.json": {"id": 4, "type": "story", "title": "Another fresh control", "time": 103, "score": 1, "descendants": 0, "url": "https://example.net/d"},
        }
        with patch("ordivon_studio.observatory_hacker_news._fetch_json", side_effect=lambda url, timeout=20.0: values[url]):
            observations = collect_hacker_news(top_limit=2, new_limit=2)
        self.assertEqual([item["artifact"]["externalId"] for item in observations], ["1", "2", "3", "4"])
        self.assertEqual([item["selection"]["basis"] for item in observations], ["top-ranked", "top-ranked", "new-control", "new-control"])
        self.assertTrue(all(item["acquisition"]["bytesOwned"] is False for item in observations))

    def test_apple_chart_is_rank_signal_not_winner_control(self) -> None:
        document = {
            "feed": {
                "results": [
                    {"id": "a", "name": "Song One", "artistName": "A", "releaseDate": "2026-01-01", "genres": [{"name": "Pop"}], "url": "https://music.apple.com/a"},
                    {"id": "b", "name": "Song Two", "artistName": "B", "releaseDate": "2025-01-01", "genres": [{"name": "Rock"}], "url": "https://music.apple.com/b"},
                ]
            }
        }
        with patch("ordivon_studio.observatory_apple_music._fetch_json", return_value=document):
            observations = collect_apple_music(limit=2)
        self.assertEqual([item["selection"]["rank"] for item in observations], [1, 2])
        self.assertTrue(all(item["selection"]["basis"] == "chart-ranked" for item in observations))

    def test_guardian_preserves_most_viewed_editorial_and_newest_mechanisms(self) -> None:
        shared = {"type": "article", "sectionId": "world", "sectionName": "World", "webPublicationDate": "2026-08-11T00:00:00Z", "pillarName": "News"}
        response = {
            "response": {
                "mostViewed": [{**shared, "id": "a", "webTitle": "Most viewed", "webUrl": "https://g/a"}],
                "editorsPicks": [{**shared, "id": "b", "webTitle": "Editor pick", "webUrl": "https://g/b"}],
                "results": [
                    {**shared, "id": "a", "webTitle": "Most viewed", "webUrl": "https://g/a"},
                    {**shared, "id": "c", "webTitle": "Newest control", "webUrl": "https://g/c"},
                ],
            }
        }
        with patch("ordivon_studio.observatory_guardian._fetch_json", return_value=response):
            observations = collect_guardian(sections=["world"], newest_per_section=2, api_key="fixture-key")
        self.assertEqual([item["selection"]["basis"] for item in observations], ["most-viewed", "editors-pick", "newest-control"])
        self.assertEqual(observations[-1]["artifact"]["externalId"], "c")

    def test_guardian_authorized_query_never_persists_api_key_as_provenance(self) -> None:
        from unittest.mock import patch

        secret = "fixture-secret-guardian-key"
        response = {"response": {"mostViewed": [{"id": "g1", "webTitle": "Ranking"}], "results": []}}
        with patch("ordivon_studio.observatory_guardian._fetch_json", return_value=response) as fetch:
            observations = collect_guardian(sections=["world"], newest_per_section=1, api_key=secret)
        self.assertIn("api-key=fixture-secret-guardian-key", fetch.call_args.args[0])
        self.assertEqual(len(observations), 1)
        self.assertNotIn(secret, str(observations))
        self.assertNotIn("api-key", observations[0]["acquisition"]["sourceUrl"])

    def test_guardian_requires_explicit_provider_credential(self) -> None:
        with patch.dict("os.environ", {"GUARDIAN_API_KEY": ""}):
            with self.assertRaisesRegex(RuntimeError, "GUARDIAN_API_KEY"):
                collect_guardian(sections=["world"], newest_per_section=1)

    def test_snapshot_digest_binds_actual_payload(self) -> None:
        payload = {"schemaVersion": 1, "kind": "ordivon.studio-cultural-snapshot", "observations": []}
        digest = _canonical_digest(payload)
        self.assertEqual(analyze_snapshot(payload)["snapshotDigest"], digest)
        self.assertEqual(analyze_snapshot({**payload, "snapshotDigest": digest})["snapshotDigest"], digest)
        for bad in ("sha256:" + "0" * 64, "", None, 42):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "snapshotDigest"):
                analyze_snapshot({**payload, "snapshotDigest": bad})
        with self.assertRaisesRegex(ValueError, "snapshotDigest"):
            analyze_snapshot({**payload, "observations": [], "failures": [{"provider": "x"}], "snapshotDigest": digest})

    def test_undefined_standardized_contrast_preserves_observed_difference(self) -> None:
        def observation(title: str) -> dict:
            return {
                "artifact": {"title": title, "publishedAt": "2026-08-11T10:00:00Z"},
                "observedAt": "2026-08-11T12:00:00Z",
            }

        cases = [
            ([1], 1.0, None, "insufficient-pairs"),
            ([1, 1], 1.0, None, "zero-variance"),
            ([-1, -1], -1.0, None, "zero-variance"),
            ([0, 0], 0.0, None, "zero-variance"),
            ([1, 2], 1.5, 3.0, "defined"),
            ([-1, 1], 0.0, 0.0, "defined"),
        ]
        for differences, mean, standardized, standing in cases:
            with self.subTest(differences=differences):
                pairs = [
                    {
                        "candidate": observation("a" * (3 + delta)),
                        "control": observation("a" * 3),
                    }
                    for delta in differences
                ]
                rows = paired_feature_contrasts(pairs)
                row = next(item for item in rows if item["feature"] == "titleChars")
                self.assertEqual(row["pairCount"], len(differences))
                self.assertEqual(row["meanCandidateMinusControl"], mean)
                self.assertEqual(row["pairedStandardizedDifference"], standardized)
                self.assertEqual(row["standardizedDifferenceStanding"], standing)
                self.assertEqual(row["differencePopulationStdDev"], statistics.pstdev(differences))
                self.assertEqual(row["candidateGreaterRate"], sum(d > 0 for d in differences) / len(differences))
                self.assertEqual(row["equalRate"], sum(d == 0 for d in differences) / len(differences))
                defined = [item["pairedStandardizedDifference"] is not None for item in rows]
                self.assertEqual(defined, sorted(defined, reverse=True))
                json.dumps(rows, allow_nan=False)
        self.assertEqual(paired_feature_contrasts([]), [])

    def test_matched_analysis_is_explicitly_noncausal(self) -> None:
        def item(provider: str, basis: str, external_id: str, title: str, section: str = "") -> dict:
            return {
                "schemaVersion": 1,
                "kind": "ordivon.studio-cultural-observation",
                "observedAt": "2026-08-11T12:00:00Z",
                "provider": provider,
                "surface": section or "feed",
                "encounterForm": "ranked-link-feed",
                "artifact": {"externalId": external_id, "mediaKind": "article", "title": title, "canonicalUrl": f"https://example.com/{external_id}", "creator": None, "publishedAt": "2026-08-11T10:00:00Z", "descriptors": {"host": "example.com"}},
                "selection": {"basis": basis, "rank": 1, "poolSize": 2},
                "signals": {},
                "context": {"section": section} if section else {},
                "acquisition": {"mode": "metadata-reference", "sourceUrl": "https://source", "bytesOwned": False},
            }
        observations = [
            item("hacker-news", "top-ranked", "h1", "A shorter ranked title"),
            item("hacker-news", "new-control", "h2", "A somewhat longer ordinary control title"),
            item("guardian", "most-viewed", "g1", "World: ranked", "world"),
            item("guardian", "newest-control", "g2", "World ordinary control", "world"),
        ]
        pairs = build_matched_pairs(observations)
        self.assertEqual(len(pairs), 2)
        snapshot = {"schemaVersion": 1, "kind": "ordivon.studio-cultural-snapshot", "countsByProvider": {"hacker-news": 2, "guardian": 2}, "failures": [], "observations": observations}
        snapshot["snapshotDigest"] = _canonical_digest(snapshot)
        report = analyze_snapshot(snapshot, clusters=2)
        self.assertEqual(report["snapshotDigest"], snapshot["snapshotDigest"])
        self.assertEqual(report["matchedControls"]["pairCount"], 2)
        self.assertTrue(any("do not identify causal" in line for line in report["interpretationBoundary"]))
        self.assertEqual(title_features(observations[0])["hasColon"], 0.0)
        self.assertEqual(title_features(observations[2])["hasColon"], 1.0)


if __name__ == "__main__":
    unittest.main()
