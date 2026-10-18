"""Node qualification: actual EPUB 3 bytes -> epub.js -> CFI bookmark -> fresh Chromium.

Browser assets come from an intentionally preinstalled, pinned third-party npm
package in the test node; this test never installs dependencies, contacts the
Internet, uses personal files, or modifies a production Browserless profile.
"""

from __future__ import annotations

import functools
import hashlib
import http.server
import json
import os
import shutil
import sqlite3
import threading
import zipfile
from contextlib import contextmanager
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from playwright.sync_api import sync_playwright

pytestmark = pytest.mark.node_qualification

NODE_MODULES = Path(
    os.environ.get(
        "ORDIVON_EPUBJS_NODE_MODULES",
        "/tmp/ordivon-dp-epubjs-r5/node_modules",
    )
)
TITLE = "The Old City Reader — Synthetic Fixture"
ACCOUNT = "account:test-reader-only"
CHAPTERS = (
    ("chapter1.xhtml", "第一章：初见", "河边出现了第一条线索。"),
    ("chapter2.xhtml", "第二章：钟楼", "旧城钟楼响起三声，阿岚找到了蓝色钥匙。"),
    ("chapter3.xhtml", "第三章：归来", "阿岚和小舟在旧桥重新会合。"),
)


def _zip_add(archive: zipfile.ZipFile, name: str, payload: str, *, stored=False) -> None:
    info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
    archive.writestr(info, payload.encode("utf-8"))


def _make_epub(path: Path) -> None:
    entries = "\n".join(
        f'<item id="chapter{i}" href="{name}" media-type="application/xhtml+xml"/>'
        for i, (name, _, _) in enumerate(CHAPTERS, 1)
    )
    reading = "\n".join(f'<itemref idref="chapter{i}"/>' for i in range(1, 4))
    nav = "".join(f'<li><a href="{name}">{escape(title)}</a></li>' for name, title, _ in CHAPTERS)
    with zipfile.ZipFile(path, "w") as book:
        _zip_add(book, "mimetype", "application/epub+zip", stored=True)
        _zip_add(
            book,
            "META-INF/container.xml",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf"'
            ' media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        _zip_add(
            book,
            "OEBPS/content.opf",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0"'
            ' unique-identifier="id">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="id">urn:uuid:ordivon-synthetic-book-r5</dc:identifier>'
            f"<dc:title>{escape(TITLE)}</dc:title><dc:language>zh</dc:language>"
            "</metadata><manifest>"
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml"'
            ' properties="nav"/>'
            f"{entries}</manifest><spine>{reading}</spine></package>",
        )
        _zip_add(
            book,
            "OEBPS/nav.xhtml",
            '<?xml version="1.0" encoding="utf-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"'
            ' xmlns:epub="http://www.idpf.org/2007/ops">'
            "<head><title>目录</title></head><body>"
            f'<nav epub:type="toc"><ol>{nav}</ol></nav></body></html>',
        )
        for i, (name, title, clue) in enumerate(CHAPTERS, 1):
            paragraphs = "".join(
                f'<p id="p{j}">{escape(clue)} 第{j}次观察。</p>' for j in range(1, 15)
            )
            _zip_add(
                book,
                f"OEBPS/{name}",
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml">'
                f"<head><title>{escape(title)}</title></head>"
                f'<body><h1 id="section{i}">{escape(title)}</h1>{paragraphs}</body></html>',
            )


def validate_bookmark(checkpoint: dict, *, book_hash: str, account: str) -> str:
    if set(checkpoint) != {"schemaVersion", "kind", "account", "bookSha256", "locator"}:
        raise ValueError("unexpected checkpoint envelope")
    if checkpoint["schemaVersion"] != 1 or checkpoint["kind"] != "epubjs-cfi-bookmark":
        raise ValueError("unexpected checkpoint contract")
    if checkpoint["account"] != account or checkpoint["bookSha256"] != book_hash:
        raise ValueError("wrong principal or publication")
    locator = checkpoint["locator"]
    if (
        not isinstance(locator, dict)
        or locator.get("href") != "chapter2.xhtml"
        or not isinstance(locator.get("cfi"), str)
        or not locator["cfi"].startswith("epubcfi(")
    ):
        raise ValueError("incorrect EPUB location")
    return locator["cfi"]


@contextmanager
def _server(path: Path):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _reader_assets(root: Path) -> Path:
    epub = NODE_MODULES / "epubjs/dist/epub.min.js"
    jszip = NODE_MODULES / "jszip/dist/jszip.min.js"
    if not epub.is_file() or not jszip.is_file():
        pytest.skip("Pinned epubjs@0.3.93 and JSZip were not preinstalled on this node")
    shutil.copyfile(epub, root / "epub.min.js")
    shutil.copyfile(jszip, root / "jszip.min.js")
    book = root / "sample.epub"
    _make_epub(book)
    html = """<!doctype html><html lang="zh"><head><meta charset="UTF-8">
    <title>Ordivon Test Reader</title>
    <style>body{margin:0}#area{height:600px;width:900px}</style></head>
    <body><div id="area"></div>
    <script src="/jszip.min.js"></script><script src="/epub.min.js"></script>
    <script>
      window.book = ePub("/sample.epub");
      window.rendition = book.renderTo("area", {
        width: 900, height: 600, flow: "scrolled-doc"
      });
      window.openChapter = async function(target) {
        await rendition.display(target);
        const l = await rendition.currentLocation();
        return { href:l.start.href, cfi:l.start.cfi };
      };
      window.readState = async function() {
        const location = await rendition.currentLocation();
        const contents = rendition.getContents().map(
          part => part.document.body.innerText || part.document.body.textContent
        );
        return {href:location.start.href, cfi:location.start.cfi, text:contents.join(" ")};
      };
      window.loadError = null;
    </script></body></html>"""
    (root / "reader.html").write_text(html, encoding="utf-8")
    return book


def test_epubjs_real_epub_cfi_survives_new_browser_process(tmp_path: Path) -> None:
    epub = _reader_assets(tmp_path)
    book_hash = hashlib.sha256(epub.read_bytes()).hexdigest()
    with _server(tmp_path) as origin:
        with sync_playwright() as pw:
            chrome = next(
                Path("/root/.cache/ms-playwright").glob(
                    "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"
                ),
                None,
            )
            if chrome is None:
                pytest.skip("No preinstalled node-owned Chromium headless shell")
            browser = pw.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 1040, "height": 700})
                failures = []
                page.on("pageerror", lambda error: failures.append(str(error)))
                page.goto(f"{origin}/reader.html")
                bookmarked = page.evaluate("() => window.openChapter('chapter2.xhtml')")
                before = page.evaluate("() => window.readState()")
                assert "旧城钟楼" in before["text"]
                assert bookmarked["href"] == "chapter2.xhtml"
                assert bookmarked["cfi"].startswith("epubcfi(")
                checkpoint = {
                    "schemaVersion": 1,
                    "kind": "epubjs-cfi-bookmark",
                    "account": ACCOUNT,
                    "bookSha256": book_hash,
                    "locator": bookmarked,
                }
                (tmp_path / "checkpoint.json").write_text(
                    json.dumps(checkpoint, ensure_ascii=False), encoding="utf-8"
                )
                assert not failures, failures
            finally:
                browser.close()
        restored = json.loads((tmp_path / "checkpoint.json").read_text(encoding="utf-8"))
        cfi = validate_bookmark(restored, book_hash=book_hash, account=ACCOUNT)
        with sync_playwright() as pw:
            chrome = next(
                Path("/root/.cache/ms-playwright").glob(
                    "chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell"
                ),
                None,
            )
            if chrome is None:
                pytest.skip("No preinstalled node-owned Chromium headless shell")
            browser = pw.chromium.launch(headless=True, executable_path=str(chrome))
            try:
                page = browser.new_page(viewport={"width": 1040, "height": 700})
                page.goto(f"{origin}/reader.html")
                after = page.evaluate("(cfi) => window.openChapter(cfi)", cfi)
                seen = page.evaluate("() => window.readState()")
                assert after["href"] == "chapter2.xhtml"
                assert seen["href"] == before["href"]
                assert seen["cfi"] == bookmarked["cfi"]
                assert "旧城钟楼" in seen["text"]
            finally:
                browser.close()


def test_bookmark_rejects_wrong_account_book_and_corruption(tmp_path: Path) -> None:
    epub = tmp_path / "book.epub"
    _make_epub(epub)
    book_hash = hashlib.sha256(epub.read_bytes()).hexdigest()
    bookmark = {
        "schemaVersion": 1,
        "kind": "epubjs-cfi-bookmark",
        "account": ACCOUNT,
        "bookSha256": book_hash,
        "locator": {"href": "chapter2.xhtml", "cfi": "epubcfi(/6/4!/4/2)"},
    }
    assert validate_bookmark(bookmark, book_hash=book_hash, account=ACCOUNT)
    with pytest.raises(ValueError, match="principal or publication"):
        validate_bookmark(bookmark, book_hash=book_hash, account="account:other")
    with pytest.raises(ValueError, match="principal or publication"):
        validate_bookmark(bookmark, book_hash="00" * 32, account=ACCOUNT)
    bookmark["locator"]["cfi"] = "forged"
    with pytest.raises(ValueError, match="EPUB location"):
        validate_bookmark(bookmark, book_hash=book_hash, account=ACCOUNT)


def test_chinese_local_fts_with_short_query_fallback() -> None:
    # No second persistent datastore: disposable derived index over source text.
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE notes USING fts5(source, passage, tokenize='trigram')")
    db.executemany(
        "INSERT INTO notes VALUES (?,?)",
        [(name, text) for name, _, text in CHAPTERS],
    )

    def find(term: str):
        if len(term) < 3:
            return db.execute(
                "SELECT source FROM notes WHERE instr(passage, ?) > 0", (term,)
            ).fetchall()
        return db.execute("SELECT source FROM notes WHERE notes MATCH ?", (f'"{term}"',)).fetchall()

    assert find("旧城钟楼") == [("chapter2.xhtml",)]
    assert find("钟楼") == [("chapter2.xhtml",)]
    assert find("不存在") == []


def test_epubjs_real_epub_renders_on_existing_browserless_cdp(tmp_path: Path) -> None:
    """Reuse the already-qualified test-only Browserless carrier, not a second driver."""
    from test_digital_presence_browserless_qualification import _isolated_browserless

    book = _reader_assets(tmp_path)
    assert zipfile.is_zipfile(book)
    with _server(tmp_path) as origin, _isolated_browserless() as substrate:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(substrate["endpoint"], timeout=15000)
            try:
                context = browser.contexts[0] if browser.contexts else browser.new_context()
                page = context.new_page()
                page.goto(f"{origin}/reader.html")
                location = page.evaluate("() => window.openChapter('chapter2.xhtml')")
                observed = page.evaluate("() => window.readState()")
                assert location["href"] == "chapter2.xhtml"
                assert location["cfi"].startswith("epubcfi(")
                assert "旧城钟楼" in observed["text"]
                assert location["cfi"] == observed["cfi"]
            finally:
                browser.close()
