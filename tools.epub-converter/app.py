"""AO3 HTML-to-EPUB3 converter web service."""

from __future__ import annotations

import asyncio
import base64
import errno
import hashlib
import hmac
import logging
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from bs4 import BeautifulSoup
from fasthtml.common import (
    A,
    Body,
    Button,
    Div,
    FastHTML,
    Form,
    H1,
    H2,
    Head,
    Header,
    Html,
    Input,
    Label,
    Li,
    Main,
    Meta,
    P,
    Section,
    Small,
    Span,
    Style,
    Title,
    Ul,
    to_xml,
)
from starlette.datastructures import UploadFile
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("ao3-to-epub")

EPUB_MEDIA_TYPE = "application/epub+zip"
CHUNK_SIZE = 64 * 1024
MULTIPART_OVERHEAD_BYTES = 64 * 1024
DEFAULT_TITLE = "Untitled"
DEFAULT_AUTHOR = "Unknown Author"
DEFAULT_LANG = "en"
MAX_FILENAME_LENGTH = 150
SESSION_COOKIE_NAME = "ao3_session"
PUBLIC_PATHS = frozenset({"/health", "/login", "/logout"})

# Common AO3 language display names mapped to BCP 47 language tags.
LANGUAGE_NAME_MAP: dict[str, str] = {
    "arabic": "ar",
    "العربية": "ar",
    "bulgarian": "bg",
    "български": "bg",
    "catalan": "ca",
    "català": "ca",
    "chinese": "zh",
    "中文": "zh",
    "中文-普通话 國語": "zh",
    "中文-粤语 廣東話": "zh-yue",
    "croatian": "hr",
    "hrvatski": "hr",
    "czech": "cs",
    "čeština": "cs",
    "danish": "da",
    "dansk": "da",
    "dutch": "nl",
    "nederlands": "nl",
    "english": "en",
    "finnish": "fi",
    "suomi": "fi",
    "french": "fr",
    "français": "fr",
    "german": "de",
    "deutsch": "de",
    "greek": "el",
    "ελληνικά": "el",
    "hebrew": "he",
    "עברית": "he",
    "hindi": "hi",
    "हिन्दी": "hi",
    "hungarian": "hu",
    "magyar": "hu",
    "indonesian": "id",
    "bahasa indonesia": "id",
    "italian": "it",
    "italiano": "it",
    "japanese": "ja",
    "日本語": "ja",
    "korean": "ko",
    "한국어": "ko",
    "norwegian": "no",
    "norsk": "no",
    "polish": "pl",
    "polski": "pl",
    "portuguese": "pt",
    "português": "pt",
    "português brasileiro": "pt-BR",
    "português europeu": "pt-PT",
    "romanian": "ro",
    "română": "ro",
    "russian": "ru",
    "русский": "ru",
    "slovak": "sk",
    "slovenčina": "sk",
    "spanish": "es",
    "español": "es",
    "swedish": "sv",
    "svenska": "sv",
    "thai": "th",
    "ไทย": "th",
    "turkish": "tr",
    "türkçe": "tr",
    "ukrainian": "uk",
    "українська": "uk",
    "vietnamese": "vi",
    "tiếng việt": "vi",
}

BCP47_RE = re.compile(r"^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*$")
ALLOWED_FILENAME_CHARS_RE = re.compile(r"[^A-Za-z0-9ÄÖÜäöüß _-]+")
WHITESPACE_RE = re.compile(r"\s+")


class ConversionError(Exception):
    """Raised when Pandoc conversion fails or times out."""

    def __init__(self, message: str, status_code: int = 500) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class Settings:
    """Runtime settings loaded from environment variables."""

    archive_dir: Path
    max_upload_mb: int = 25
    pandoc_timeout_seconds: int = 60
    max_archive_list: int = 50
    auth_users: dict[str, str] = field(default_factory=dict)
    auth_secret: str = ""
    auth_cookie_days: int = 30

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def auth_enabled(self) -> bool:
        return bool(self.auth_users)

    @property
    def auth_cookie_max_age(self) -> int:
        return self.auth_cookie_days * 86400

    @classmethod
    def from_env(cls) -> Settings:
        archive_dir = Path(os.getenv("ARCHIVE_DIR", "/app/archives"))
        max_upload_mb = _parse_positive_int("MAX_UPLOAD_MB", 25)
        pandoc_timeout = _parse_positive_int("PANDOC_TIMEOUT_SECONDS", 60)
        auth_users = parse_auth_users(os.getenv("AUTH_USERS"))
        auth_secret = os.getenv("AUTH_SECRET", "").strip()
        auth_cookie_days = _parse_positive_int("AUTH_COOKIE_DAYS", 30)
        return cls(
            archive_dir=archive_dir,
            max_upload_mb=max_upload_mb,
            pandoc_timeout_seconds=pandoc_timeout,
            auth_users=auth_users,
            auth_secret=auth_secret,
            auth_cookie_days=auth_cookie_days,
        )


@dataclass(frozen=True)
class BookMetadata:
    """Extracted AO3 work metadata passed to Pandoc."""

    title: str
    author: str
    lang: str


@dataclass(frozen=True)
class ArchiveEntry:
    """Summary metadata for a stored EPUB file."""

    filename: str
    size_bytes: int
    modified_at: datetime


def parse_auth_users(raw: str | None) -> dict[str, str]:
    """Parse comma-separated 'username:password' entries from AUTH_USERS."""
    if not raw or not raw.strip():
        return {}
    users: dict[str, str] = {}
    for item in raw.split(","):
        entry = item.strip()
        if not entry:
            continue
        if ":" not in entry:
            logger.warning("Ignoring malformed AUTH_USERS entry without ':'")
            continue
        username, password = entry.split(":", 1)
        username = username.strip()
        if not username or not password:
            logger.warning("Ignoring AUTH_USERS entry with empty username or password")
            continue
        users[username] = password
    return users


def verify_credentials(users: Mapping[str, str], username: str, password: str) -> bool:
    """Verify username and password using constant-time comparison."""
    expected = users.get(username)
    if expected is None:
        hmac.compare_digest(password, "")
        return False
    return hmac.compare_digest(expected, password)


def create_session_token(
    username: str,
    secret: str,
    max_age_seconds: int,
    now: int | None = None,
) -> str:
    """Create an HMAC-SHA256 signed session cookie token."""
    expires_at = (now if now is not None else int(time.time())) + max_age_seconds
    payload_bytes = f"{username}\n{expires_at}".encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(payload_bytes).decode("ascii")
    signature = hmac.new(
        secret.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return f"{payload_b64}.{signature}"


def verify_session_token(
    token: str | None,
    secret: str,
    users: Mapping[str, str],
    now: int | None = None,
) -> str | None:
    """Validate a signed session token and return the authenticated username."""
    if not token or "." not in token:
        return None
    payload_b64, signature = token.rsplit(".", 1)
    expected_sig = hmac.new(
        secret.encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(signature, expected_sig):
        return None
    try:
        decoded = base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8")
        username, expires_raw = decoded.rsplit("\n", 1)
        expires_at = int(expires_raw)
    except (ValueError, UnicodeDecodeError):
        return None
    current_time = now if now is not None else int(time.time())
    if expires_at <= current_time:
        return None
    if username not in users:
        return None
    return username


def verify_basic_auth_header(header_value: str | None, users: Mapping[str, str]) -> str | None:
    """Validate an HTTP Basic Authorization header and return the username."""
    if not header_value:
        return None
    parts = header_value.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "basic":
        return None
    try:
        decoded = base64.b64decode(parts[1].strip(), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    if ":" not in decoded:
        return None
    username, password = decoded.split(":", 1)
    if verify_credentials(users, username, password):
        return username
    return None


def _safe_next_path(next_path: str | None) -> str:
    """Allow only local relative redirect targets to prevent open redirects."""
    if not next_path or not next_path.startswith("/") or next_path.startswith("//"):
        return "/"
    if "\\" in next_path or "\r" in next_path or "\n" in next_path:
        return "/"
    return next_path


def _is_https_request(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    return forwarded_proto.split(",", 1)[0].strip().lower() == "https"


def _wants_html(request: Request) -> bool:
    accept = request.headers.get("accept", "")
    return request.method == "GET" and "text/html" in accept.lower()


def _parse_positive_int(env_name: str, default: int) -> int:
    raw = os.getenv(env_name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        logger.warning("Invalid %s=%r; falling back to %d", env_name, raw, default)
        return default
    if value <= 0:
        logger.warning("Non-positive %s=%r; falling back to %d", env_name, raw, default)
        return default
    return value


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    return WHITESPACE_RE.sub(" ", unicodedata.normalize("NFC", value)).strip()


def normalize_language(raw_value: str | None) -> str | None:
    """Normalize a language tag or AO3 language display name to BCP 47."""
    cleaned = _clean_text(raw_value)
    if not cleaned:
        return None

    lowered = cleaned.lower()
    if lowered in LANGUAGE_NAME_MAP:
        return LANGUAGE_NAME_MAP[lowered]

    # Handle underscore-separated locales such as "en_US" or "de_AT".
    normalized_tag = cleaned.replace("_", "-")
    if BCP47_RE.match(normalized_tag):
        parts = normalized_tag.split("-")
        parts[0] = parts[0].lower()
        return "-".join(parts)

    # Match prefix names such as "Deutsch (Österreich)".
    base_name = lowered.split("(", 1)[0].strip()
    if base_name in LANGUAGE_NAME_MAP:
        return LANGUAGE_NAME_MAP[base_name]

    return None


def _extract_language(soup: BeautifulSoup) -> str:
    # 1. Explicit AO3 metadata field (<dd class="language"> or <dt>Language:</dt><dd>...</dd>).
    dd_lang = soup.select_one("dd.language")
    if dd_lang is not None:
        lang = normalize_language(dd_lang.get_text(" ", strip=True))
        if lang:
            return lang

    for dt in soup.find_all("dt"):
        label = _clean_text(dt.get_text(" ", strip=True)).rstrip(":").lower()
        if label in {"language", "sprache"}:
            dd = dt.find_next_sibling("dd")
            if dd is not None:
                lang = normalize_language(dd.get_text(" ", strip=True))
                if lang:
                    return lang

    # 2. HTML root lang / xml:lang attribute.
    html_tag = soup.find("html")
    if html_tag is not None:
        for attr in ("lang", "xml:lang"):
            raw = html_tag.get(attr)
            if isinstance(raw, str):
                lang = normalize_language(raw)
                if lang:
                    return lang

    # 3. Document <meta> language headers.
    for meta in soup.find_all("meta"):
        name = str(meta.get("name") or meta.get("http-equiv") or "").strip().lower()
        if name in {"language", "content-language", "dc.language"}:
            content = meta.get("content")
            if isinstance(content, str):
                lang = normalize_language(content.split(",", 1)[0])
                if lang:
                    return lang

    return DEFAULT_LANG


def _extract_title(soup: BeautifulSoup, fallback_filename: str) -> str:
    for selector in ("#preface .meta h1", "#preface h1", ".meta h1", "h1"):
        heading = soup.select_one(selector)
        if heading is not None:
            title = _clean_text(heading.get_text(" ", strip=True))
            if title:
                return title

    if fallback_filename:
        stem = PurePosixPath(fallback_filename.replace("\\", "/")).stem.replace("_", " ")
        cleaned_stem = _clean_text(stem)
        if cleaned_stem:
            return cleaned_stem

    return DEFAULT_TITLE


def _extract_author(soup: BeautifulSoup) -> str:
    # Prefer author links inside #preface, falling back to anywhere in the document.
    author_links = soup.select('#preface a[rel="author"]') or soup.select('a[rel="author"]')
    authors: list[str] = []
    seen: set[str] = set()
    for link in author_links:
        name = _clean_text(link.get_text(" ", strip=True))
        if name and name not in seen:
            seen.add(name)
            authors.append(name)
    if authors:
        return ", ".join(authors)

    byline = soup.select_one("#preface .byline") or soup.select_one(".byline")
    if byline is not None:
        text = _clean_text(byline.get_text(" ", strip=True))
        text = re.sub(r"^by\s+", "", text, flags=re.IGNORECASE).strip()
        if text:
            return text

    return DEFAULT_AUTHOR


def extract_metadata(html_content: bytes | str, fallback_filename: str = "") -> BookMetadata:
    """Parse AO3 HTML and extract title, author, and language metadata."""
    soup = BeautifulSoup(html_content, "lxml")
    return BookMetadata(
        title=_extract_title(soup, fallback_filename),
        author=_extract_author(soup),
        lang=_extract_language(soup),
    )


def sanitize_filename_part(value: str, fallback: str) -> str:
    """Keep only alphanumeric chars, German umlauts, spaces, '-', and '_'."""
    normalized = unicodedata.normalize("NFC", value or "")
    cleaned = ALLOWED_FILENAME_CHARS_RE.sub("", normalized)
    cleaned = WHITESPACE_RE.sub(" ", cleaned).strip(" .-_")
    return cleaned or fallback


def build_archive_filename(
    title: str,
    author: str,
    timestamp: datetime | None = None,
    collision_index: int = 0,
    max_length: int = MAX_FILENAME_LENGTH,
) -> str:
    """Build a sanitized EPUB filename within max_length characters."""
    safe_title = sanitize_filename_part(title, DEFAULT_TITLE)
    safe_author = sanitize_filename_part(author, DEFAULT_AUTHOR)

    if timestamp is not None:
        ts_part = timestamp.strftime("%Y%m%d-%H%M%S")
        extra = f"-{collision_index}" if collision_index > 0 else ""
        suffix = f"_{ts_part}{extra}.epub"
    else:
        suffix = ".epub"

    separator = " - "
    max_stem_length = max_length - len(suffix)
    combined = f"{safe_title}{separator}{safe_author}"

    if len(combined) > max_stem_length:
        # Preserve a readable author portion while dedicating the rest to the title.
        max_author_length = max(16, max_stem_length // 3)
        if len(safe_author) > max_author_length:
            safe_author = safe_author[:max_author_length].rstrip(" .-_") or DEFAULT_AUTHOR
        max_title_length = max(1, max_stem_length - len(separator) - len(safe_author))
        safe_title = safe_title[:max_title_length].rstrip(" .-_") or DEFAULT_TITLE
        combined = f"{safe_title}{separator}{safe_author}"

    return f"{combined}{suffix}"


def _build_pandoc_command(
    input_path: Path,
    output_path: Path,
    metadata: BookMetadata,
) -> list[str]:
    return [
        "pandoc",
        str(input_path),
        "-f",
        "html-native_divs",
        "-t",
        "epub3",
        "--sandbox",
        "--toc",
        "--split-level=2",
        "--metadata",
        f"title={metadata.title}",
        "--metadata",
        f"author={metadata.author}",
        "--metadata",
        f"lang={metadata.lang}",
        "-o",
        str(output_path),
    ]


def convert_html_to_epub(
    input_path: Path,
    output_path: Path,
    metadata: BookMetadata,
    timeout: int = 60,
) -> None:
    """Run Pandoc in sandbox mode to convert an HTML file to EPUB3."""
    cmd = _build_pandoc_command(input_path, output_path, metadata)
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        logger.error("Pandoc executable not found")
        raise ConversionError("Pandoc is not installed on the server.", status_code=500) from exc
    except subprocess.TimeoutExpired as exc:
        logger.error("Pandoc timed out after %ds for title=%r", timeout, metadata.title)
        raise ConversionError(
            f"Conversion timed out after {timeout} seconds.",
            status_code=504,
        ) from exc

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        logger.error("Pandoc failed (rc=%d): %s", result.returncode, stderr)
        raise ConversionError(
            "Failed to convert HTML to EPUB.",
            status_code=422,
        )

    if not output_path.is_file() or output_path.stat().st_size == 0:
        logger.error("Pandoc exited 0 but produced no EPUB output")
        raise ConversionError("Conversion produced an empty EPUB file.", status_code=500)


def archive_epub(
    source_epub: Path,
    archive_dir: Path,
    title: str,
    author: str,
    now: datetime | None = None,
) -> Path:
    """Atomically store a converted EPUB in archive_dir without overwriting existing files."""
    archive_dir.mkdir(parents=True, exist_ok=True)
    staging_path = archive_dir / f".staging-{uuid.uuid4().hex}.epub"

    try:
        shutil.copyfile(source_epub, staging_path)

        base_name = build_archive_filename(title, author)
        target_path = archive_dir / base_name

        if _try_atomic_publish(staging_path, target_path):
            return target_path

        # Collision detected: append timestamp (and numeric suffix if same second).
        timestamp = now or datetime.now()
        for collision_index in range(0, 1000):
            candidate_name = build_archive_filename(
                title,
                author,
                timestamp=timestamp,
                collision_index=collision_index,
            )
            candidate_path = archive_dir / candidate_name
            if _try_atomic_publish(staging_path, candidate_path):
                return candidate_path

        raise ConversionError("Could not allocate a unique archive filename.", status_code=500)
    finally:
        staging_path.unlink(missing_ok=True)


def _try_atomic_publish(staging_path: Path, target_path: Path) -> bool:
    """Publish staging_path to target_path without clobbering an existing file."""
    try:
        os.link(staging_path, target_path)
        return True
    except FileExistsError:
        return False
    except OSError as exc:
        # Fallback for filesystems without hard-link support.
        if exc.errno not in {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV}:
            raise
        if target_path.exists():
            return False
        shutil.move(str(staging_path), str(target_path))
        return True


def resolve_archive_path(archive_dir: Path, filename: str) -> Path | None:
    """Safely resolve a requested archive filename inside archive_dir."""
    if not filename or filename.startswith(".") or not filename.endswith(".epub"):
        return None
    if Path(filename).name != filename or "/" in filename or "\\" in filename:
        return None

    base_dir = archive_dir.resolve()
    candidate = (base_dir / filename).resolve()
    if not candidate.is_relative_to(base_dir):
        return None
    if not candidate.is_file():
        return None
    return candidate


def list_archives(archive_dir: Path, limit: int = 50) -> list[ArchiveEntry]:
    """Return archived EPUB files ordered newest first."""
    if not archive_dir.is_dir():
        return []

    entries: list[ArchiveEntry] = []
    for path in archive_dir.iterdir():
        if path.name.startswith(".") or path.suffix.lower() != ".epub":
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        if not path.is_file():
            continue
        entries.append(
            ArchiveEntry(
                filename=path.name,
                size_bytes=stat.st_size,
                modified_at=datetime.fromtimestamp(stat.st_mtime),
            )
        )

    entries.sort(key=lambda item: item.modified_at, reverse=True)
    return entries[:limit]


def format_file_size(size_bytes: int) -> str:
    """Format byte size into a concise human-readable string."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.2f} MB"


async def _read_upload_to_path(
    upload: UploadFile,
    destination: Path,
    max_bytes: int,
) -> int:
    """Stream an UploadFile to destination while enforcing a hard byte limit."""
    total_bytes = 0

    with destination.open("wb") as handle:
        while True:
            chunk = await upload.read(CHUNK_SIZE)
            if not chunk:
                break
            total_bytes += len(chunk)
            if total_bytes > max_bytes:
                raise ConversionError(
                    f"Uploaded file exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB.",
                    status_code=413,
                )
            handle.write(chunk)

    if total_bytes == 0:
        raise ConversionError("Uploaded file is empty.", status_code=400)

    return total_bytes


def _convert_and_archive_sync(
    input_path: Path,
    output_path: Path,
    original_filename: str,
    settings: Settings,
) -> Path:
    metadata = extract_metadata(input_path.read_bytes(), fallback_filename=original_filename)
    logger.info(
        "Converting file=%r title=%r author=%r lang=%r",
        original_filename,
        metadata.title,
        metadata.author,
        metadata.lang,
    )
    convert_html_to_epub(
        input_path=input_path,
        output_path=output_path,
        metadata=metadata,
        timeout=settings.pandoc_timeout_seconds,
    )
    return archive_epub(
        source_epub=output_path,
        archive_dir=settings.archive_dir,
        title=metadata.title,
        author=metadata.author,
    )


PAGE_CSS = """
:root {
  color-scheme: light dark;
  --bg: #f6f7f9;
  --card: #ffffff;
  --text: #16181d;
  --muted: #5c6370;
  --border: #dcdfe6;
  --accent: #990000;
  --accent-hover: #7a0000;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #111318;
    --card: #1a1d24;
    --text: #edf0f5;
    --muted: #9aa3b2;
    --border: #2c313c;
    --accent: #cc3333;
    --accent-hover: #e04444;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
}
main {
  max-width: 680px;
  margin: 0 auto;
  padding: 1.5rem 1rem 3rem;
}
header {
  margin-bottom: 1.5rem;
}
h1 {
  font-size: 1.6rem;
  margin: 0 0 0.35rem;
}
h2 {
  font-size: 1.1rem;
  margin: 0 0 0.85rem;
}
.subtitle {
  margin: 0;
  color: var(--muted);
  font-size: 0.95rem;
}
.card {
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 1.25rem;
  margin-bottom: 1.25rem;
}
label {
  display: block;
  font-weight: 600;
  margin-bottom: 0.5rem;
}
input[type="file"],
input[type="text"],
input[type="password"] {
  display: block;
  width: 100%;
  padding: 0.75rem;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: transparent;
  color: var(--text);
  margin-bottom: 0.75rem;
  font-size: 0.95rem;
}
input[type="file"] {
  border-style: dashed;
}
button {
  width: 100%;
  padding: 0.85rem 1rem;
  border: none;
  border-radius: 8px;
  background: var(--accent);
  color: #ffffff;
  font-size: 1rem;
  font-weight: 600;
  cursor: pointer;
}
button:hover {
  background: var(--accent-hover);
}
.header-row {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 1rem;
}
.user-bar {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  font-size: 0.85rem;
  color: var(--muted);
  white-space: nowrap;
}
.logout-btn {
  width: auto;
  padding: 0.35rem 0.7rem;
  font-size: 0.82rem;
  background: transparent;
  color: var(--muted);
  border: 1px solid var(--border);
}
.logout-btn:hover {
  background: var(--border);
  color: var(--text);
}
.error-banner {
  margin: 0 0 1rem;
  padding: 0.7rem 0.85rem;
  border-radius: 8px;
  border: 1px solid var(--accent);
  color: var(--accent);
  font-size: 0.9rem;
  font-weight: 500;
}
.hint {
  display: block;
  margin-top: 0.65rem;
  color: var(--muted);
  font-size: 0.85rem;
}
.archive-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.archive-item {
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
  padding: 0.75rem 0;
  border-top: 1px solid var(--border);
}
.archive-item:first-child {
  border-top: none;
  padding-top: 0;
}
.archive-link {
  color: var(--accent);
  text-decoration: none;
  font-weight: 600;
  word-break: break-word;
}
.archive-link:hover {
  text-decoration: underline;
}
.archive-meta {
  color: var(--muted);
  font-size: 0.82rem;
}
.empty-state {
  margin: 0;
  color: var(--muted);
  font-size: 0.92rem;
}
"""


def _render_home(
    settings: Settings,
    archives: list[ArchiveEntry],
    username: str | None = None,
):
    if archives:
        archive_content = Ul(
            *[
                Li(
                    A(
                        entry.filename,
                        href=f"/archives/{quote(entry.filename, safe='')}",
                        cls="archive-link",
                    ),
                    Span(
                        f"{format_file_size(entry.size_bytes)} · "
                        f"{entry.modified_at.strftime('%Y-%m-%d %H:%M')}",
                        cls="archive-meta",
                    ),
                    cls="archive-item",
                )
                for entry in archives
            ],
            cls="archive-list",
        )
    else:
        archive_content = P("No archived EPUB files yet.", cls="empty-state")

    user_controls = (
        Div(
            Span(username),
            Form(
                Button("Sign out", type="submit", cls="logout-btn"),
                action="/logout",
                method="post",
            ),
            cls="user-bar",
        )
        if settings.auth_enabled and username
        else None
    )

    return (
        Title("AO3 to EPUB Converter"),
        Main(
            Header(
                Div(
                    Div(
                        H1("AO3 to EPUB"),
                        P(
                            "Convert downloaded AO3 HTML stories into clean EPUB3 books for Apple Books.",
                            cls="subtitle",
                        ),
                    ),
                    user_controls,
                    cls="header-row",
                ),
            ),
            Section(
                H2("Convert HTML"),
                Form(
                    Label("AO3 HTML File", fr="file"),
                    Input(
                        type="file",
                        id="file",
                        name="file",
                        accept=".html,.htm,text/html",
                        required=True,
                    ),
                    Button("Convert to EPUB", type="submit"),
                    Small(
                        f"Accepted formats: .html, .htm · Max size: {settings.max_upload_mb} MB",
                        cls="hint",
                    ),
                    action="/convert",
                    method="post",
                    enctype="multipart/form-data",
                ),
                cls="card",
            ),
            Section(
                H2("Recent Archives"),
                Div(archive_content),
                cls="card",
            ),
        ),
    )


def _render_login_body(next_path: str = "/", error_message: str | None = None):
    error_el = P(error_message, cls="error-banner") if error_message else None
    return Main(
        Header(
            H1("AO3 to EPUB"),
            P("Sign in to convert and access archived EPUB files.", cls="subtitle"),
        ),
        Section(
            H2("Sign in"),
            error_el,
            Form(
                Input(type="hidden", name="next", value=next_path),
                Label("Username", fr="username"),
                Input(
                    type="text",
                    id="username",
                    name="username",
                    autocomplete="username",
                    required=True,
                    autofocus=True,
                ),
                Label("Password", fr="password"),
                Input(
                    type="password",
                    id="password",
                    name="password",
                    autocomplete="current-password",
                    required=True,
                ),
                Button("Sign in", type="submit"),
                action="/login",
                method="post",
            ),
            cls="card",
        ),
    )


def _render_login_response(
    next_path: str = "/",
    error_message: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    page = Html(
        Head(
            Meta(charset="utf-8"),
            Meta(name="viewport", content="width=device-width, initial-scale=1"),
            Title("Sign in · AO3 to EPUB"),
            Style(PAGE_CSS),
        ),
        Body(_render_login_body(next_path=next_path, error_message=error_message)),
        lang="en",
    )
    return HTMLResponse(f"<!doctype html>\n{to_xml(page)}", status_code=status_code)


def create_app(settings: Settings | None = None) -> FastHTML:
    """Create and configure the FastHTML application."""
    cfg = settings or Settings.from_env()

    auth_secret = cfg.auth_secret
    if cfg.auth_enabled and not auth_secret:
        auth_secret = secrets.token_hex(32)
        logger.warning(
            "AUTH_USERS is set without AUTH_SECRET; using an ephemeral secret "
            "(browser sessions will reset on container restart)."
        )

    application = FastHTML(
        pico=False,
        default_hdrs=False,
        hdrs=(
            Meta(charset="utf-8"),
            Meta(name="viewport", content="width=device-width, initial-scale=1"),
            Style(PAGE_CSS),
        ),
    )
    rt = application.route

    if cfg.auth_enabled:

        async def auth_middleware(request: Request, call_next):
            if request.url.path in PUBLIC_PATHS:
                return await call_next(request)

            user = verify_session_token(
                request.cookies.get(SESSION_COOKIE_NAME),
                auth_secret,
                cfg.auth_users,
            )
            if user is None:
                user = verify_basic_auth_header(
                    request.headers.get("authorization"),
                    cfg.auth_users,
                )

            if user is None:
                if _wants_html(request):
                    next_target = _safe_next_path(request.url.path)
                    return RedirectResponse(
                        url=f"/login?next={quote(next_target, safe='/')}",
                        status_code=303,
                    )
                return JSONResponse(
                    {"error": "Authentication required."},
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="AO3 to EPUB"'},
                )

            request.state.user = user
            return await call_next(request)

        application.add_middleware(BaseHTTPMiddleware, dispatch=auth_middleware)

    @rt("/login", methods=["GET"])
    def login_page(request: Request):
        if not cfg.auth_enabled:
            return RedirectResponse(url="/", status_code=303)
        next_target = _safe_next_path(request.query_params.get("next"))
        existing = verify_session_token(
            request.cookies.get(SESSION_COOKIE_NAME),
            auth_secret,
            cfg.auth_users,
        )
        if existing is not None:
            return RedirectResponse(url=next_target, status_code=303)
        return _render_login_response(next_path=next_target)

    @rt("/login", methods=["POST"])
    async def login_submit(request: Request):
        if not cfg.auth_enabled:
            return RedirectResponse(url="/", status_code=303)

        form = await request.form(max_files=0, max_fields=10)
        try:
            username = str(form.get("username") or "").strip()
            password = str(form.get("password") or "")
            next_target = _safe_next_path(str(form.get("next") or "/"))
        finally:
            await form.close()

        if not verify_credentials(cfg.auth_users, username, password):
            return _render_login_response(
                next_path=next_target,
                error_message="Invalid username or password.",
                status_code=401,
            )

        token = create_session_token(username, auth_secret, cfg.auth_cookie_max_age)
        response = RedirectResponse(url=next_target, status_code=303)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            max_age=cfg.auth_cookie_max_age,
            httponly=True,
            samesite="lax",
            secure=_is_https_request(request),
            path="/",
        )
        return response

    @rt("/logout", methods=["POST"])
    def logout():
        target = "/login" if cfg.auth_enabled else "/"
        response = RedirectResponse(url=target, status_code=303)
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return response

    @rt("/", methods=["GET"])
    def index(request: Request):
        archives = list_archives(cfg.archive_dir, limit=cfg.max_archive_list)
        username = getattr(request.state, "user", None)
        return _render_home(cfg, archives, username=username)

    @rt("/health", methods=["GET"])
    def health():
        return JSONResponse({"status": "ok"})

    @rt("/convert", methods=["POST"])
    async def convert(request: Request):
        content_length_header = request.headers.get("content-length")
        if content_length_header is not None:
            try:
                content_length = int(content_length_header)
            except ValueError:
                return JSONResponse({"error": "Invalid Content-Length header."}, status_code=400)
            if content_length > cfg.max_upload_bytes + MULTIPART_OVERHEAD_BYTES:
                return JSONResponse(
                    {
                        "error": (
                            f"Uploaded file exceeds maximum allowed size of {cfg.max_upload_mb} MB."
                        )
                    },
                    status_code=413,
                )

        form = await request.form(max_files=1, max_fields=10)
        try:
            upload = form.get("file")
            if not isinstance(upload, UploadFile):
                return JSONResponse({"error": "Missing form field 'file'."}, status_code=400)

            original_filename = upload.filename or ""
            with tempfile.TemporaryDirectory(prefix="ao3-epub-") as tmp_dir_name:
                tmp_dir = Path(tmp_dir_name)
                input_path = tmp_dir / "input.html"
                output_path = tmp_dir / "output.epub"

                try:
                    await _read_upload_to_path(
                        upload=upload,
                        destination=input_path,
                        max_bytes=cfg.max_upload_bytes,
                    )
                    archived_path = await asyncio.to_thread(
                        _convert_and_archive_sync,
                        input_path,
                        output_path,
                        original_filename,
                        cfg,
                    )
                except ConversionError as exc:
                    return JSONResponse({"error": str(exc)}, status_code=exc.status_code)
        finally:
            await form.close()

        return FileResponse(
            path=archived_path,
            media_type=EPUB_MEDIA_TYPE,
            filename=archived_path.name,
        )

    @rt("/archives/{filename:path}", methods=["GET"])
    def download_archive(filename: str):
        target = resolve_archive_path(cfg.archive_dir, filename)
        if target is None:
            return JSONResponse({"error": "Archive file not found."}, status_code=404)
        return FileResponse(
            path=target,
            media_type=EPUB_MEDIA_TYPE,
            filename=target.name,
        )

    return application


app = create_app()
