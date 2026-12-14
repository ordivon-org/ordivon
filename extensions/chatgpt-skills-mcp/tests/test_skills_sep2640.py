from __future__ import annotations

import asyncio
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import Client
from mcp.shared.subscriptions import ResourceUpdated

ROOT = Path(__file__).resolve().parents[1]
for candidate in (ROOT / "src", ROOT / "scripts"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

try:
    import httpx2
except ImportError as exc:  # pragma: no cover
    raise unittest.SkipTest(f"Skills MCP runtime dependencies unavailable: {exc}")

from skills_mcp import CatalogProvider, McpSettings, build_app, build_server  # noqa: E402

from ordivon_skills.sep2640 import (  # noqa: E402
    AgentSkillsConformanceError,
    parse_skill_uri,
    parse_standard_frontmatter,
    skill_entry,
)


def write_skill(root: Path, name: str, description: str, *, extra: str = "") -> Path:
    package = root / name
    package.mkdir(parents=True, exist_ok=True)
    skill = package / "SKILL.md"
    skill.write_text(
        "---\n"
        f"name: {name}\n"
        f"description: {description}\n"
        f"{extra}"
        "---\n\n"
        f"# {name}\n",
        encoding="utf-8",
    )
    return package


class Sep2640SkillsTests(unittest.TestCase):
    def make_fixture(self):
        td = tempfile.TemporaryDirectory()
        base = Path(td.name)
        user = base / "user"
        alpha = write_skill(user, "alpha", "Use for alpha workflows")
        (alpha / "references").mkdir()
        (alpha / "references" / "guide.md").write_text("guide-v1\n", encoding="utf-8")
        write_skill(
            user,
            "dialect",
            "Dialect-specific metadata must stay off the standard wire",
            extra="homepage: https://example.invalid\n",
        )
        write_skill(
            user,
            "nested-meta",
            "Nested metadata is not the Agent Skills string map",
            extra='metadata:\n  openclaw:\n    requires:\n      bins: ["demo"]\n',
        )
        system = user / ".system"
        write_skill(system, "installer", "Explicit-only installer")
        config = {
            "schemaVersion": 2,
            "ttlMs": 30000,
            "workspaces": {},
            "standardDiscovery": {"user": False, "projects": False},
            "additionalSources": [],
            "compatibilitySources": [
                {
                    "sourceId": "user",
                    "root": str(user),
                    "scope": "user",
                    "trust": "APPROVED",
                    "implicitDenyPrefixes": [".system"],
                }
            ],
        }
        config_file = base / "skills.json"
        config_file.write_text(json.dumps(config), encoding="utf-8")
        token_file = base / "token"
        token_file.write_text("x" * 64, encoding="utf-8")
        token_file.chmod(0o600)
        return td, base, CatalogProvider(config_file), token_file

    def test_owner_refresh_publishes_only_changed_globally_readable_main_resource(self):
        td, base, provider, _token = self.make_fixture()
        self.addCleanup(td.cleanup)
        stable = "skill://ordivon/user/alpha/SKILL.md"
        hidden = "skill://ordivon/user/installer/SKILL.md"
        main = base / "user" / "alpha" / "SKILL.md"

        async def exercise():
            async with Client(build_server(provider), raise_exceptions=True) as client:
                original = await client.read_resource(stable)
                before = getattr(original, "contents", original)[0].text
                old = provider.get().by_skill_id("user/alpha", invocation_mode="explicit")
                immutable = f"skill://user/alpha/{old.package_revision.removeprefix('sha256:')}/SKILL.md"
                async with client.listen(
                    tools_list_changed=True,
                    resources_list_changed=True,
                    resource_subscriptions=(stable, hidden, immutable),
                ) as stream:
                    self.assertIn(stable, stream.honored.resource_subscriptions)

                    async def refresh():
                        result = await client.call_tool("skills.list", {"forceRefresh": True})
                        self.assertFalse(result.is_error)

                    async def no_event():
                        with self.assertRaises(TimeoutError):
                            await asyncio.wait_for(anext(stream), timeout=0.2)

                    unchanged_revision = provider.get().catalog_revision
                    await refresh()
                    self.assertEqual(provider.get().catalog_revision, unchanged_revision)
                    await no_event()
                    main.write_text(before + "\nUpdated owner content.\n", encoding="utf-8")
                    await refresh()
                    event = await asyncio.wait_for(anext(stream), timeout=3)
                    self.assertIsInstance(event, ResourceUpdated)
                    self.assertEqual(str(event.uri), stable)
                    result = await client.read_resource(stable)
                    self.assertEqual(
                        getattr(result, "contents", result)[0].text,
                        main.read_text(encoding="utf-8"),
                    )
                    await no_event()  # no directory event or immutable URI update
                    previous_main = provider.get().by_skill_id(
                        "user/alpha", invocation_mode="explicit"
                    )
                    (base / "user" / "alpha" / "references" / "guide.md").write_text(
                        "changed reference only\n", encoding="utf-8"
                    )
                    await refresh()
                    next_main = provider.get().by_skill_id(
                        "user/alpha", invocation_mode="explicit"
                    )
                    self.assertNotEqual(next_main.package_revision, previous_main.package_revision)
                    self.assertEqual(next_main.instruction_digest, previous_main.instruction_digest)
                    await no_event()
                    previous_hidden = provider.get().by_skill_id(
                        "user/installer", invocation_mode="explicit"
                    )
                    self.assertFalse(previous_hidden.implicit_invocation)
                    private = base / "user" / ".system" / "installer" / "SKILL.md"
                    private.write_text(
                        private.read_text(encoding="utf-8") + "\nChanged hidden content.\n",
                        encoding="utf-8",
                    )
                    await refresh()
                    next_hidden = provider.get().by_skill_id(
                        "user/installer", invocation_mode="explicit"
                    )
                    self.assertNotEqual(
                        next_hidden.instruction_digest, previous_hidden.instruction_digest
                    )
                    self.assertFalse(next_hidden.implicit_invocation)
                    await no_event()

        asyncio.run(exercise())

    def test_agent_skills_standard_gate_is_strict_only_on_standard_surface(self) -> None:
        td, base, provider, _token = self.make_fixture()
        self.addCleanup(td.cleanup)
        catalog = provider.get(force_refresh=True)
        alpha = catalog.by_skill_id("user/alpha", invocation_mode="explicit")
        entry = skill_entry(alpha)
        self.assertEqual(entry.frontmatter["name"], "alpha")
        self.assertEqual(parse_skill_uri(entry.uri), ("user", "alpha", "SKILL.md"))
        self.assertTrue(any(item.uri.endswith("/references/guide.md") for item in entry.resources))

        dialect = catalog.by_skill_id("user/dialect", invocation_mode="explicit")
        with self.assertRaises(AgentSkillsConformanceError):
            skill_entry(dialect)
        nested = catalog.by_skill_id("user/nested-meta", invocation_mode="explicit")
        with self.assertRaises(AgentSkillsConformanceError):
            skill_entry(nested)

        mismatch = base / "mismatch-folder"
        mismatch.mkdir()
        (mismatch / "SKILL.md").write_text(
            "---\nname: another-name\ndescription: mismatch\n---\n# x\n",
            encoding="utf-8",
        )
        with self.assertRaises(AgentSkillsConformanceError):
            parse_standard_frontmatter(mismatch)

    def test_standard_public_skill_frontmatter_rejects_duplicate_keys(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            sample = Path(temporary) / "sample"
            sample.mkdir()
            for text in (
                "---\\nname: other\\nname: sample\\ndescription: good\\n---\\n",
                "---\\nname: sample\\ndescription: other\\ndescription: good\\n---\\n",
                "---\\nname: sample\\ndescription: good\\nmetadata:\\n  owner: first\\n  owner: second\\n---\\n",
            ):
                (sample / "SKILL.md").write_text(text.replace("\\n", "\n"), encoding="utf-8")
                with self.subTest(text=text):
                    with self.assertRaisesRegex(
                        AgentSkillsConformanceError, "duplicate YAML mapping key"
                    ):
                        parse_standard_frontmatter(sample)

    def test_standard_manifest_requires_the_actual_admitted_scan_not_just_live_bytes(self) -> None:
        td, base, provider, _token = self.make_fixture()
        self.addCleanup(td.cleanup)
        catalog = provider.get(force_refresh=True)
        record = catalog.by_skill_id("user/alpha", invocation_mode="explicit")
        original_entry = skill_entry(record)
        self.assertEqual(original_entry.frontmatter["name"], "alpha")

        guide = base / "user" / "alpha" / "references" / "guide.md"
        guide.write_text("post-scan mutation\n", encoding="utf-8")
        with self.assertRaisesRegex(AgentSkillsConformanceError, "admitted"):
            skill_entry(record)

        instruction = base / "user" / "alpha" / "SKILL.md"
        instruction.write_text(
            "---\nname: alpha\ndescription: Unscanned update\n---\n# changed\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(AgentSkillsConformanceError, "admitted"):
            skill_entry(record)

        refreshed = provider.get(force_refresh=True)
        admitted = refreshed.by_skill_id("user/alpha", invocation_mode="explicit")
        self.assertEqual(skill_entry(admitted).frontmatter["description"], "Unscanned update")

    def test_unicode_name_round_trip_and_exact_parent_match_follow_agent_skills_spec(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = Path(td.name)
        user = base / "user"
        write_skill(user, "技能-2", "Unicode portable skill")
        config = {
            "schemaVersion": 2,
            "ttlMs": 30000,
            "workspaces": {},
            "standardDiscovery": {"user": False, "projects": False},
            "additionalSources": [],
            "compatibilitySources": [
                {
                    "sourceId": "user",
                    "root": str(user),
                    "scope": "user",
                    "trust": "APPROVED",
                }
            ],
        }
        config_file = base / "skills.json"
        config_file.write_text(json.dumps(config), encoding="utf-8")
        catalog = CatalogProvider(config_file).get(force_refresh=True)
        record = catalog.by_skill_id("user/技能-2", invocation_mode="explicit")
        entry = skill_entry(record)
        self.assertEqual(entry.frontmatter["name"], "技能-2")
        self.assertEqual(
            entry.uri,
            "skill://ordivon/user/%E6%8A%80%E8%83%BD-2/SKILL.md",
        )
        self.assertEqual(parse_skill_uri(entry.uri), ("user", "技能-2", "SKILL.md"))

        decomposed = base / "cafe\u0301"
        decomposed.mkdir()
        (decomposed / "SKILL.md").write_text(
            "---\nname: café\ndescription: Canonically equivalent but not exact\n---\n# Cafe\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(AgentSkillsConformanceError, "parent directory"):
            parse_standard_frontmatter(decomposed)

    def test_standard_frontmatter_preserves_published_optional_fields(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name) / "rich"
        root.mkdir(parents=True)
        (root / "SKILL.md").write_text(
            "---\n"
            "name: rich\n"
            "description: Rich portable metadata\n"
            "license: Apache-2.0\n"
            "compatibility: Requires git\n"
            "metadata:\n  author: example-org\n  version: '1.0'\n"
            "allowed-tools: Read Bash(git:*)\n"
            "---\n# Rich\n",
            encoding="utf-8",
        )
        parsed = parse_standard_frontmatter(root)
        self.assertEqual(parsed["license"], "Apache-2.0")
        self.assertEqual(parsed["metadata"], {"author": "example-org", "version": "1.0"})
        self.assertEqual(parsed["allowed-tools"], "Read Bash(git:*)")

    def test_disabled_skill_source_denies_all_standard_mcp_consumers(self) -> None:
        """Actual SEP-2640 list/get/read obeys the same typed policy.

        Uses a valid URI obtained from an enabled catalog, so disabled
        get/read cannot pass merely by rejecting malformed resource names.
        This tests fresh source configuration; TTL revocation is separate.
        """
        td, base, initial_provider, token_file = self.make_fixture()
        self.addCleanup(td.cleanup)
        record = initial_provider.get(force_refresh=True).by_skill_id(
            "user/alpha", invocation_mode="explicit"
        )
        valid_uri = skill_entry(record).uri
        config_file = base / "skills.json"
        original = json.loads(config_file.read_text(encoding="utf-8"))
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }

        async def exercise(app, enabled: bool) -> None:
            async with app.app.router.lifespan_context(app.app):
                transport = httpx2.ASGITransport(app=app)
                async with httpx2.AsyncClient(
                    transport=transport, base_url="http://127.0.0.1:8895"
                ) as client:
                    async def call(method: str, params: dict, request_id: int):
                        response = await client.post(
                            "/mcp",
                            headers={
                                "Authorization": "Bearer " + "x" * 64,
                                "MCP-Protocol-Version": "2026-07-28",
                                "Mcp-Method": method,
                                **(
                                    {"Mcp-Name": params["uri"]}
                                    if method == "resources/read"
                                    else {}
                                ),
                                "Accept": "application/json",
                            },
                            json={
                                "jsonrpc": "2.0",
                                "id": request_id,
                                "method": method,
                                "params": {**params, "_meta": meta},
                            },
                        )
                        self.assertIn(response.status_code, (200, 400), response.text)
                        payload = response.json()
                        if response.status_code == 400:
                            self.assertIn("error", payload, payload)
                        return payload

                    listed = await call("skills/list", {}, 1)
                    self.assertNotIn("error", listed, listed)
                    names = [
                        row["frontmatter"]["name"]
                        for row in listed["result"]["skills"]
                    ]
                    self.assertEqual("alpha" in names, enabled)
                    for request_id, method in enumerate(
                        ("skills/get", "resources/read"), 2
                    ):
                        response = await call(method, {"uri": valid_uri}, request_id)
                        if enabled:
                            self.assertNotIn("error", response, response)
                            self.assertIn("result", response)
                        else:
                            self.assertIn("error", response, response)
                            self.assertNotIn("result", response)

        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                config = json.loads(json.dumps(original))
                config["compatibilitySources"][0]["enabled"] = enabled
                config_file.write_text(json.dumps(config), encoding="utf-8")
                app = build_app(
                    McpSettings(config_file, token_file=token_file),
                    CatalogProvider(config_file),
                    "x" * 64,
                )
                asyncio.run(exercise(app, enabled))

    def test_skill_entry_rejects_transient_resource_manifest_bytes(self) -> None:
        from unittest import mock

        td, base, provider, _token = self.make_fixture()
        self.addCleanup(td.cleanup)
        catalog = provider.get(force_refresh=True)
        record = catalog.by_skill_id("user/alpha", invocation_mode="explicit")
        guide = base / "user" / "alpha" / "references" / "guide.md"
        original_read_bytes = Path.read_bytes
        guide_reads = 0

        def transient_read(path: Path) -> bytes:
            nonlocal guide_reads
            if path == guide:
                guide_reads += 1
                # Pre package scan sees admitted bytes, resource_manifest sees a
                # transient replacement, post package scan sees admitted bytes.
                if guide_reads == 2:
                    return b"transient-unapproved"
            return original_read_bytes(path)

        with mock.patch.object(Path, "read_bytes", transient_read):
            with self.assertRaises(AgentSkillsConformanceError):
                skill_entry(record)
        self.assertEqual(guide.read_text(encoding="utf-8"), "guide-v1\n")

    def test_skill_entry_rejects_transient_frontmatter_bytes(self) -> None:
        from unittest import mock

        td, base, provider, _token = self.make_fixture()
        self.addCleanup(td.cleanup)
        catalog = provider.get(force_refresh=True)
        record = catalog.by_skill_id("user/alpha", invocation_mode="explicit")
        skill = base / "user" / "alpha" / "SKILL.md"
        original_read_bytes = Path.read_bytes
        skill_reads = 0
        transient = (
            b"---\n"
            b"name: alpha\n"
            b"description: transient-unapproved\n"
            b"---\n\n"
            b"# alpha\n"
        )

        def transient_read(path: Path) -> bytes:
            nonlocal skill_reads
            if path == skill:
                skill_reads += 1
                # Current skill_entry reads the admitted instruction once, then
                # parse_standard_frontmatter reads a second independent snapshot.
                if skill_reads == 3:
                    return transient
            return original_read_bytes(path)

        with mock.patch.object(Path, "read_bytes", transient_read):
            entry = skill_entry(record)
        self.assertEqual(entry.frontmatter["description"], "Use for alpha workflows")
        self.assertNotIn("transient-unapproved", str(entry.value()))
        self.assertNotIn("transient-unapproved", skill.read_text(encoding="utf-8"))

    def test_http_sep2640_list_get_and_resources_read_are_digest_consistent(self) -> None:
        td, base, provider, token_file = self.make_fixture()
        self.addCleanup(td.cleanup)
        settings = McpSettings(base / "skills.json", token_file=token_file)
        app = build_app(settings, provider, "x" * 64)
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }

        async def call(client, method: str, params: dict, request_id: int):
            payload = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": {**params, "_meta": meta},
            }
            response = await client.post(
                "/mcp",
                headers={
                    "Authorization": "Bearer " + "x" * 64,
                    "MCP-Protocol-Version": "2026-07-28",
                    "Mcp-Method": method,
                    **({"Mcp-Name": params["uri"]} if method == "resources/read" else {}),
                    "Accept": "application/json",
                },
                json=payload,
            )
            self.assertEqual(response.status_code, 200, response.text)
            row = response.json()
            self.assertNotIn("error", row, row)
            return row["result"]

        async def exercise():
            async with app.app.router.lifespan_context(app.app):
                transport = httpx2.ASGITransport(app=app)
                async with httpx2.AsyncClient(
                    transport=transport, base_url="http://127.0.0.1:8895"
                ) as client:
                    listed = await call(client, "skills/list", {}, 1)
                    alpha = next(skill for skill in listed["skills"] if skill["frontmatter"]["name"] == "alpha")
                    got = await call(client, "skills/get", {"uri": alpha["uri"]}, 2)
                    read = await call(client, "resources/read", {"uri": alpha["uri"]}, 3)
                    explicit = await call(
                        client,
                        "skills/get",
                        {"uri": "skill://ordivon/user/installer/SKILL.md"},
                        4,
                    )
                    return listed, alpha, got, read, explicit

        listed, alpha, got, read, explicit = asyncio.run(exercise())
        names = {skill["frontmatter"]["name"] for skill in listed["skills"]}
        self.assertIn("alpha", names)
        self.assertNotIn("dialect", names)
        self.assertNotIn("nested-meta", names)
        self.assertNotIn("installer", names)  # explicit-only, not implicit discovery
        self.assertEqual(listed["resultType"], "complete")
        self.assertEqual(listed["cacheScope"], "private")
        self.assertEqual(got["skill"], alpha)
        self.assertEqual(explicit["skill"]["frontmatter"]["name"], "installer")

        manifest = {item["uri"]: item for item in alpha["resources"]}
        skill_bytes = (base / "user" / "alpha" / "SKILL.md").read_bytes()
        self.assertEqual(
            manifest[alpha["uri"]]["digest"],
            "sha256:" + hashlib.sha256(skill_bytes).hexdigest(),
        )
        self.assertEqual(manifest[alpha["uri"]]["size"], len(skill_bytes))
        [content] = read["contents"]
        self.assertEqual(content["uri"], alpha["uri"])
        self.assertEqual(content["text"].encode("utf-8"), skill_bytes)

    def test_standard_wire_never_serves_unscanned_replacement_bytes(self) -> None:
        td, base, provider, token_file = self.make_fixture()
        self.addCleanup(td.cleanup)
        settings = McpSettings(base / "skills.json", token_file=token_file)
        app = build_app(settings, provider, "x" * 64)
        uri = "skill://ordivon/user/alpha/SKILL.md"
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }

        async def call(client, method: str, params: dict, request_id: int):
            payload = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": {**params, "_meta": meta},
            }
            response = await client.post(
                "/mcp",
                headers={
                    "Authorization": "Bearer " + "x" * 64,
                    "MCP-Protocol-Version": "2026-07-28",
                    "Mcp-Method": method,
                    **({"Mcp-Name": params["uri"]} if method == "resources/read" else {}),
                    "Accept": "application/json",
                },
                json=payload,
            )
            self.assertIn(response.status_code, (200, 400, 500), response.text)
            return response.json()

        async def exercise():
            async with app.app.router.lifespan_context(app.app):
                transport = httpx2.ASGITransport(app=app)
                async with httpx2.AsyncClient(
                    transport=transport, base_url="http://127.0.0.1:8895"
                ) as client:
                    baseline = await call(client, "skills/list", {}, 1)
                    self.assertIn(
                        "alpha",
                        [r["frontmatter"]["name"] for r in baseline["result"]["skills"]],
                    )
                    # The provider's positive scan verdict is still cached.
                    guide = base / "user" / "alpha" / "references" / "guide.md"
                    guide.write_text("unscanned replacement", encoding="utf-8")
                    listed = await call(client, "skills/list", {}, 2)
                    got = await call(client, "skills/get", {"uri": uri}, 3)
                    read = await call(client, "resources/read", {"uri": uri}, 4)
                    self.assertNotIn(
                        "alpha",
                        [r["frontmatter"]["name"] for r in listed["result"]["skills"]],
                    )
                    self.assertIn("error", got)
                    self.assertIn("error", read)
                    self.assertNotIn("unscanned replacement", json.dumps((listed, got, read)))
                    provider.get(force_refresh=True)
                    resumed = await call(client, "skills/list", {}, 5)
                    self.assertIn(
                        "alpha",
                        [r["frontmatter"]["name"] for r in resumed["result"]["skills"]],
                    )
        asyncio.run(exercise())

    def test_resources_read_rejects_bytes_changed_after_manifest_check(self) -> None:
        from unittest import mock

        import skills_mcp as skills_mcp_module

        td, base, provider, token_file = self.make_fixture()
        self.addCleanup(td.cleanup)
        settings = McpSettings(base / "skills.json", token_file=token_file)
        app = build_app(settings, provider, "x" * 64)
        target = base / "user" / "alpha" / "SKILL.md"
        uri = "skill://ordivon/user/alpha/SKILL.md"
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        original_manifest_contains = skills_mcp_module.manifest_contains
        mutated = False

        def contains_then_mutate(entry, requested_uri: str) -> bool:
            nonlocal mutated
            result = original_manifest_contains(entry, requested_uri)
            if result and not mutated:
                target.write_text(
                    "---\nname: alpha\ndescription: changed after manifest\n---\n\n# alpha\n",
                    encoding="utf-8",
                )
                mutated = True
            return result

        async def exercise():
            async with app.app.router.lifespan_context(app.app):
                transport = httpx2.ASGITransport(app=app)
                async with httpx2.AsyncClient(
                    transport=transport, base_url="http://127.0.0.1:8895"
                ) as client:
                    payload = {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "resources/read",
                        "params": {"uri": uri, "_meta": meta},
                    }
                    return await client.post(
                        "/mcp",
                        headers={
                            "Authorization": "Bearer " + "x" * 64,
                            "MCP-Protocol-Version": "2026-07-28",
                            "Mcp-Method": "resources/read",
                            "Mcp-Name": uri,
                            "Accept": "application/json",
                        },
                        json=payload,
                    )

        with mock.patch.object(
            skills_mcp_module,
            "manifest_contains",
            side_effect=contains_then_mutate,
        ):
            response = asyncio.run(exercise())
        self.assertEqual(response.status_code, 200, response.text)
        row = response.json()
        self.assertIn("error", row, row)
        self.assertEqual(row["error"]["code"], -32603)
        self.assertNotIn("changed after manifest", json.dumps(row, sort_keys=True))

    def test_same_name_skills_remain_distinct_standard_uris(self) -> None:
        td, base, _provider, token_file = self.make_fixture()
        self.addCleanup(td.cleanup)
        vendor = base / "vendor"
        write_skill(vendor, "alpha", "Vendor alpha with the same friendly name")
        config_path = base / "skills.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["compatibilitySources"].append(
            {
                "sourceId": "vendor",
                "root": str(vendor),
                "scope": "vendor",
                "trust": "APPROVED",
            }
        )
        config_path.write_text(json.dumps(config), encoding="utf-8")
        provider = CatalogProvider(config_path)
        settings = McpSettings(config_path, token_file=token_file)
        app = build_app(settings, provider, "x" * 64)
        meta = {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "skills/list",
            "params": {"_meta": meta},
        }

        async def exercise():
            async with app.app.router.lifespan_context(app.app):
                transport = httpx2.ASGITransport(app=app)
                async with httpx2.AsyncClient(
                    transport=transport, base_url="http://127.0.0.1:8895"
                ) as client:
                    return await client.post(
                        "/mcp",
                        headers={
                            "Authorization": "Bearer " + "x" * 64,
                            "MCP-Protocol-Version": "2026-07-28",
                            "Mcp-Method": "skills/list",
                            "Accept": "application/json",
                        },
                        json=body,
                    )

        response = asyncio.run(exercise())
        self.assertEqual(response.status_code, 200, response.text)
        skills = response.json()["result"]["skills"]
        alpha_uris = sorted(
            row["uri"] for row in skills if row["frontmatter"]["name"] == "alpha"
        )
        self.assertEqual(
            alpha_uris,
            [
                "skill://ordivon/user/alpha/SKILL.md",
                "skill://ordivon/vendor/alpha/SKILL.md",
            ],
        )

    def test_server_discover_advertises_standard_skills_extension(self) -> None:
        td, base, provider, token_file = self.make_fixture()
        self.addCleanup(td.cleanup)
        settings = McpSettings(base / "skills.json", token_file=token_file)
        app = build_app(settings, provider, "x" * 64)
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "server/discover",
            "params": {
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                    "io.modelcontextprotocol/clientInfo": {
                        "name": "sep2640-test",
                        "version": "1",
                    },
                    "io.modelcontextprotocol/clientCapabilities": {},
                },
            },
        }

        async def exercise():
            async with app.app.router.lifespan_context(app.app):
                transport = httpx2.ASGITransport(app=app)
                async with httpx2.AsyncClient(
                    transport=transport, base_url="http://127.0.0.1:8895"
                ) as client:
                    return await client.post(
                        "/mcp",
                        headers={
                            "Authorization": "Bearer " + "x" * 64,
                            "MCP-Protocol-Version": "2026-07-28",
                            "Mcp-Method": "server/discover",
                            "Accept": "application/json",
                        },
                        json=body,
                    )

        response = asyncio.run(exercise())
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()["result"]
        self.assertIn("io.modelcontextprotocol/skills", result["capabilities"]["extensions"])
        self.assertEqual(result["capabilities"]["extensions"]["io.modelcontextprotocol/skills"], {})


if __name__ == "__main__":
    unittest.main()
