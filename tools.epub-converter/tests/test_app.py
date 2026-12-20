"""Unit and integration tests for the AO3 HTML-to-EPUB3 converter."""

from __future__ import annotations

import base64
import shutil
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from starlette.testclient import TestClient

from app import (
    EPUB_MEDIA_TYPE,
    MAX_FILENAME_LENGTH,
    SESSION_COOKIE_NAME,
    Settings,
    archive_epub,
    build_archive_filename,
    create_app,
    create_session_token,
    extract_metadata,
    parse_auth_users,
    resolve_archive_path,
    sanitize_filename_part,
    verify_session_token,
)

SAMPLE_AO3_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>Über den Wolken - AutorName - Fandom</title>
</head>
<body>
  <div id="preface">
    <h2 class="toc-heading">Preface</h2>
    <div class="meta">
      <dl class="tags">
        <dt>Rating:</dt><dd>General Audiences</dd>
        <dt>Language:</dt><dd>Deutsch</dd>
      </dl>
      <h1>Über den Wolken: Teil 1 / Neustart?</h1>
      <div class="byline">by <a rel="author" href="https://archiveofourown.org/users/test">Märchen_Autor</a></div>
    </div>
  </div>
  <div id="chapters" class="userstuff">
    <h2 class="heading">Kapitel 1: Anfang</h2>
    <p>Dies ist der erste Absatz der Geschichte.</p>
    <p><img src="http://127.0.0.1:1/dead-image.png" alt="Blocked external image" /></p>
    <h2 class="heading">Kapitel 2: Reise</h2>
    <p>Und hier folgt das zweite Kapitel.</p>
  </div>
</body>
</html>
"""

SAMPLE_MULTI_AUTHOR_HTML = """<!DOCTYPE html>
<html lang="fr">
<body>
  <div id="preface">
    <div class="meta">
      <h1>Collaborative Tale</h1>
      <div class="byline">
        by <a rel="author" href="#">Alice</a> and <a rel="author" href="#">Bob</a>
      </div>
    </div>
  </div>
  <div id="chapters">
    <h2>Chapter 1</h2>
    <p>Hello world.</p>
  </div>
</body>
</html>
"""


class MetadataExtractionTests(unittest.TestCase):
    def test_extracts_ao3_title_author_and_language(self) -> None:
        meta = extract_metadata(SAMPLE_AO3_HTML, fallback_filename="fallback.html")
        self.assertEqual(meta.title, "Über den Wolken: Teil 1 / Neustart?")
        self.assertEqual(meta.author, "Märchen_Autor")
        self.assertEqual(meta.lang, "de")

    def test_extracts_multiple_authors_and_html_lang(self) -> None:
        meta = extract_metadata(SAMPLE_MULTI_AUTHOR_HTML)
        self.assertEqual(meta.title, "Collaborative Tale")
        self.assertEqual(meta.author, "Alice, Bob")
        self.assertEqual(meta.lang, "fr")

    def test_extracts_byline_fallback_without_author_link(self) -> None:
        html = '<html><body><h1>Solo</h1><div class="byline">by Anonymous Writer</div></body></html>'
        meta = extract_metadata(html)
        self.assertEqual(meta.title, "Solo")
        self.assertEqual(meta.author, "Anonymous Writer")
        self.assertEqual(meta.lang, "en")

    def test_fallbacks_when_metadata_missing(self) -> None:
        html = "<html><body><p>Plain story without headings.</p></body></html>"
        meta = extract_metadata(html, fallback_filename="my_great_fic.html")
        self.assertEqual(meta.title, "my great fic")
        self.assertEqual(meta.author, "Unknown Author")
        self.assertEqual(meta.lang, "en")


class FilenameAndArchiveTests(unittest.TestCase):
    def test_sanitize_keeps_alnum_umlauts_spaces_dash_underscore(self) -> None:
        cleaned = sanitize_filename_part("Über: den/Wolken?!_2026 - Teil #1", "Untitled")
        self.assertEqual(cleaned, "Über denWolken_2026 - Teil 1")

    def test_build_archive_filename_enforces_max_length(self) -> None:
        long_title = "A" * 200
        long_author = "B" * 80
        name = build_archive_filename(long_title, long_author)
        self.assertLessEqual(len(name), MAX_FILENAME_LENGTH)
        self.assertTrue(name.endswith(".epub"))
        self.assertIn(" - ", name)

        ts_name = build_archive_filename(
            long_title,
            long_author,
            timestamp=datetime(2026, 12, 20, 22, 30, 0),
        )
        self.assertLessEqual(len(ts_name), MAX_FILENAME_LENGTH)
        self.assertTrue(ts_name.endswith("_20261220-223000.epub"))

    def test_archive_collision_appends_timestamp_and_never_overwrites(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            archive_dir = tmp_path / "archives"
            src1 = tmp_path / "v1.epub"
            src2 = tmp_path / "v2.epub"
            src3 = tmp_path / "v3.epub"
            src1.write_bytes(b"EPUB-V1")
            src2.write_bytes(b"EPUB-V2")
            src3.write_bytes(b"EPUB-V3")

            fixed_now = datetime(2026, 12, 20, 22, 45, 10)
            p1 = archive_epub(src1, archive_dir, "Story", "Author", now=fixed_now)
            p2 = archive_epub(src2, archive_dir, "Story", "Author", now=fixed_now)
            p3 = archive_epub(src3, archive_dir, "Story", "Author", now=fixed_now)

            self.assertEqual(p1.name, "Story - Author.epub")
            self.assertEqual(p2.name, "Story - Author_20261220-224510.epub")
            self.assertEqual(p3.name, "Story - Author_20261220-224510-1.epub")
            self.assertEqual(p1.read_bytes(), b"EPUB-V1")
            self.assertEqual(p2.read_bytes(), b"EPUB-V2")
            self.assertEqual(p3.read_bytes(), b"EPUB-V3")

    def test_resolve_archive_path_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            archive_dir = tmp_path / "archives"
            archive_dir.mkdir()
            valid = archive_dir / "Book - Author.epub"
            valid.write_bytes(b"data")
            outside = tmp_path / "secret.epub"
            outside.write_bytes(b"secret")

            self.assertEqual(resolve_archive_path(archive_dir, "Book - Author.epub"), valid.resolve())
            self.assertIsNone(resolve_archive_path(archive_dir, "../secret.epub"))
            self.assertIsNone(resolve_archive_path(archive_dir, "/etc/passwd"))
            self.assertIsNone(resolve_archive_path(archive_dir, ".hidden.epub"))
            self.assertIsNone(resolve_archive_path(archive_dir, "sub/Book - Author.epub"))


class HttpEndpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.archive_dir = Path(self._tmp.name) / "archives"
        self.settings = Settings(archive_dir=self.archive_dir, max_upload_mb=1)
        self.client = TestClient(create_app(self.settings))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_health_endpoint(self) -> None:
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_home_page_renders_upload_form(self) -> None:
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn('action="/convert"', response.text)
        self.assertIn('accept=".html,.htm,text/html"', response.text)

    def test_convert_rejects_missing_file(self) -> None:
        response = self.client.post("/convert", data={"other": "value"})
        self.assertEqual(response.status_code, 400)

    def test_convert_rejects_empty_file(self) -> None:
        response = self.client.post(
            "/convert",
            files={"file": ("empty.html", b"", "text/html")},
        )
        self.assertEqual(response.status_code, 400)

    def test_convert_rejects_oversized_file(self) -> None:
        oversized = b"x" * (1024 * 1024 + 10)
        response = self.client.post(
            "/convert",
            files={"file": ("big.html", oversized, "text/html")},
        )
        self.assertEqual(response.status_code, 413)

    def test_archive_download_blocks_traversal_and_missing(self) -> None:
        self.assertEqual(self.client.get("/archives/does-not-exist.epub").status_code, 404)
        self.assertEqual(self.client.get("/archives/..%2Fsecret.epub").status_code, 404)
        self.assertEqual(self.client.get("/archives/sub/file.epub").status_code, 404)

    @unittest.skipUnless(shutil.which("pandoc"), "pandoc binary is required for full conversion test")
    def test_full_end_to_end_conversion_and_archive_download(self) -> None:
        response = self.client.post(
            "/convert",
            files={"file": ("story.html", SAMPLE_AO3_HTML.encode("utf-8"), "text/html")},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], EPUB_MEDIA_TYPE)
        self.assertIn("attachment", response.headers["content-disposition"])

        # Validate returned EPUB3 archive structure and metadata.
        epub_path = self.archive_dir / "Über den Wolken Teil 1 Neustart - Märchen_Autor.epub"
        self.assertTrue(epub_path.is_file())
        self.assertEqual(response.content, epub_path.read_bytes())

        with zipfile.ZipFile(epub_path, "r") as zf:
            names = zf.namelist()
            self.assertIn("mimetype", names)
            self.assertEqual(zf.read("mimetype"), b"application/epub+zip")
            opf_candidates = [n for n in names if n.endswith(".opf")]
            self.assertTrue(opf_candidates)
            opf_xml = zf.read(opf_candidates[0]).decode("utf-8")
            self.assertIn("Über den Wolken: Teil 1 / Neustart?", opf_xml)
            self.assertIn("Märchen_Autor", opf_xml)
            self.assertIn("<dc:language>de</dc:language>", opf_xml)
            nav_candidates = [n for n in names if n.endswith("nav.xhtml")]
            self.assertTrue(nav_candidates)
            nav_xml = zf.read(nav_candidates[0]).decode("utf-8")
            self.assertIn("Kapitel 1: Anfang", nav_xml)
            self.assertIn("Kapitel 2: Reise", nav_xml)
            chapter_files = [n for n in names if n.startswith("EPUB/text/ch") and n.endswith(".xhtml")]
            self.assertGreaterEqual(len(chapter_files), 3)

        # Second conversion of same story creates a timestamped copy without overwriting.
        response2 = self.client.post(
            "/convert",
            files={"file": ("story.html", SAMPLE_AO3_HTML.encode("utf-8"), "text/html")},
        )
        self.assertEqual(response2.status_code, 200)
        archived_files = sorted(p.name for p in self.archive_dir.glob("*.epub"))
        self.assertEqual(len(archived_files), 2)

        # Home page lists the archived file with a working download link.
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        encoded_name = quote(epub_path.name, safe="")
        self.assertIn(f"/archives/{encoded_name}", home.text)

        dl = self.client.get(f"/archives/{encoded_name}")
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl.headers["content-type"], EPUB_MEDIA_TYPE)
        self.assertEqual(dl.content, epub_path.read_bytes())


class AuthenticationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.archive_dir = Path(self._tmp.name) / "archives"
        self.users = parse_auth_users("demo:PW4demo!,alice:pass:with:colons")
        self.settings = Settings(
            archive_dir=self.archive_dir,
            max_upload_mb=1,
            auth_users=self.users,
            auth_secret="test-secret-key-for-unit-tests",
            auth_cookie_days=30,
        )
        self.client = TestClient(create_app(self.settings))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _basic_header(self, username: str, password: str) -> dict[str, str]:
        token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {token}"}

    def test_parse_auth_users_supports_colons_in_password_and_empty_input(self) -> None:
        self.assertEqual(parse_auth_users(""), {})
        self.assertEqual(parse_auth_users(None), {})
        self.assertEqual(
            parse_auth_users("demo:PW4demo!, alice:a:b:c , invalid_entry"),
            {"demo": "PW4demo!", "alice": "a:b:c"},
        )

    def test_session_token_roundtrip_expiry_and_tamper_rejection(self) -> None:
        token = create_session_token("demo", "secret", max_age_seconds=60, now=1000)
        self.assertEqual(verify_session_token(token, "secret", self.users, now=1050), "demo")
        self.assertIsNone(verify_session_token(token, "secret", self.users, now=1060))
        self.assertIsNone(verify_session_token(token + "x", "secret", self.users, now=1050))
        self.assertIsNone(verify_session_token(token, "wrong-secret", self.users, now=1050))
        self.assertIsNone(verify_session_token(token, "secret", {"other": "pw"}, now=1050))

    def test_health_remains_public_when_auth_enabled(self) -> None:
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_unauthenticated_requests_are_blocked(self) -> None:
        # Browser HTML request redirects to /login.
        browser_resp = self.client.get(
            "/",
            headers={"Accept": "text/html"},
            follow_redirects=False,
        )
        self.assertEqual(browser_resp.status_code, 303)
        self.assertEqual(browser_resp.headers["location"], "/login?next=/")

        # API / Shortcut POST returns 401 with Basic challenge.
        api_resp = self.client.post(
            "/convert",
            files={"file": ("story.html", SAMPLE_AO3_HTML.encode("utf-8"), "text/html")},
        )
        self.assertEqual(api_resp.status_code, 401)
        self.assertIn("Basic", api_resp.headers.get("www-authenticate", ""))

        archive_resp = self.client.get("/archives/anything.epub")
        self.assertEqual(archive_resp.status_code, 401)

    def test_login_cookie_flow_logout_and_open_redirect_protection(self) -> None:
        # Wrong password returns 401.
        bad = self.client.post(
            "/login",
            data={"username": "demo", "password": "wrong", "next": "/"},
            follow_redirects=False,
        )
        self.assertEqual(bad.status_code, 401)
        self.assertIn("Invalid username or password", bad.text)

        # Valid login with external next target falls back safely to '/'.
        ok = self.client.post(
            "/login",
            data={"username": "demo", "password": "PW4demo!", "next": "https://evil.example"},
            follow_redirects=False,
        )
        self.assertEqual(ok.status_code, 303)
        self.assertEqual(ok.headers["location"], "/")
        self.assertIn(SESSION_COOKIE_NAME, ok.cookies)
        set_cookie_header = ok.headers.get("set-cookie", "").lower()
        self.assertIn("httponly", set_cookie_header)
        self.assertIn("samesite=lax", set_cookie_header)

        # Authenticated home page renders user bar and upload form.
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("Sign out", home.text)
        self.assertIn("demo", home.text)

        # Logout clears session cookie.
        out = self.client.post("/logout", follow_redirects=False)
        self.assertEqual(out.status_code, 303)
        self.assertEqual(out.headers["location"], "/login")

        after = self.client.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
        self.assertEqual(after.status_code, 303)

    @unittest.skipUnless(shutil.which("pandoc"), "pandoc binary is required for full conversion test")
    def test_basic_auth_allows_shortcut_conversion_without_cookie(self) -> None:
        # Invalid Basic Auth fails.
        bad = self.client.post(
            "/convert",
            headers=self._basic_header("demo", "nope"),
            files={"file": ("story.html", SAMPLE_AO3_HTML.encode("utf-8"), "text/html")},
        )
        self.assertEqual(bad.status_code, 401)

        # Valid Basic Auth (including password containing colons) succeeds.
        ok = self.client.post(
            "/convert",
            headers=self._basic_header("alice", "pass:with:colons"),
            files={"file": ("story.html", SAMPLE_AO3_HTML.encode("utf-8"), "text/html")},
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.headers["content-type"], EPUB_MEDIA_TYPE)


if __name__ == "__main__":
    unittest.main()
