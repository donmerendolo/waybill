"""Where the manifest comes from: the plugin's YAML box, or a URL (manifest_url).

With a URL, Plan and Apply download the manifest on every run. A failed
download stops the run, so Apply never works from an old or partial copy.

For a raw.githubusercontent.com URL, the commit that last changed the file is
looked up first (GitHub API) and the file is downloaded at that commit, so the
run knows which commit it used and never gets a stale cached copy. If the
lookup fails, the file is downloaded as before, without commit details.

After a successful Apply, the plugin records what it applied, shown in the
plugin settings: last_applied.json in its data directory (Dispatcharr 0.34+),
or Dispatcharr's Django cache (Redis) on versions without a data directory.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

URL_SETTING = "manifest_url"
TOKEN_SETTING = "manifest_url_token"
TIMEOUT_SECONDS = 20
MAX_BYTES = 2 * 1024 * 1024

# https://github.com/<owner>/<repo>/blob/<ref>/<path> -> raw file
_GITHUB_BLOB = re.compile(r"^https://github\.com/([^/]+)/([^/]+)/(?:blob|raw)/(.+)$")
# https://raw.githubusercontent.com/<owner>/<repo>/[refs/heads/|refs/tags/]<ref>/<path>
# shortcut: a ref containing "/" is read as ref + path; its lookup fails and the
# file is downloaded without commit details. Parse refs via the API if needed.
_GITHUB_RAW = re.compile(
    r"^https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/"
    r"(?:refs/(?:heads|tags)/)?([^/]+)/([^?#]+)$"
)
APPLIED_FILE = "last_applied.json"
_APPLIED_CACHE_KEY = "waybill:last_applied"


class ManifestSourceError(Exception):
    """The manifest could not be read from its source."""


@dataclass(frozen=True)
class ManifestSource:
    text: str
    # "settings" or the URL it was downloaded from (without query or credentials)
    origin: str
    size: int = 0
    sha256: str = ""
    # GitHub only: the commit that last changed the file, and a link to the
    # file at that commit.
    commit: str = ""
    commit_date: str = ""  # ISO 8601, UTC
    commit_message: str = ""  # first line
    view_url: str = ""

    def describe(self) -> str:
        if self.origin == "settings":
            return "Manifest: from the plugin settings"
        text = (
            f"Manifest: downloaded from {self.origin} "
            f"({self.size / 1024:.1f} KB, sha256 {self.sha256[:12]})"
        )
        if self.commit:
            text += (
                f", commit {self.commit[:7]} ({_local(self.commit_date)}): "
                f"{self.commit_message}"
            )
        return text


def normalise_url(url: str) -> str:
    """Accept a GitHub page link and turn it into its raw file link."""
    url = url.strip()
    match = _GITHUB_BLOB.match(url)
    if match:
        owner, repo, rest = match.groups()
        return f"https://raw.githubusercontent.com/{owner}/{repo}/{rest}"
    return url


def display_url(url: str) -> str:
    """The URL without user info, query or fragment, safe to write to the log."""
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return urllib.parse.urlunsplit((parts.scheme, host, parts.path, "", ""))


Opener = Callable[[urllib.request.Request, float], Any]


def _default_opener(request: urllib.request.Request, timeout: float) -> Any:
    return urllib.request.urlopen(request, timeout=timeout)


def _github_commit(
    url: str, headers: dict[str, str], opener: Opener
) -> "tuple[str, dict[str, str]] | None":
    """(URL of the file at its last commit, commit details) for a GitHub raw
    URL, or None when it is not one or the lookup fails."""
    match = _GITHUB_RAW.match(url)
    if not match:
        return None
    owner, repo, ref, path = match.groups()
    query = urllib.parse.urlencode(
        {"sha": ref, "path": urllib.parse.unquote(path), "per_page": 1}
    )
    api = f"https://api.github.com/repos/{owner}/{repo}/commits?{query}"
    request = urllib.request.Request(
        api, headers={**headers, "Accept": "application/vnd.github+json"}
    )
    try:
        with opener(request, TIMEOUT_SECONDS) as response:
            commit = json.loads(response.read(MAX_BYTES))[0]
        sha = commit["sha"]
        details = {
            "commit": sha,
            "commit_date": commit["commit"]["committer"]["date"],
            "commit_message": commit["commit"]["message"].splitlines()[0],
            "view_url": f"https://github.com/{owner}/{repo}/blob/{sha}/{path}",
        }
    except Exception:  # noqa: BLE001 - optional details; download the file as before
        return None
    return f"https://raw.githubusercontent.com/{owner}/{repo}/{sha}/{path}", details


def fetch(
    url: str, token: str = "", opener: Opener = _default_opener
) -> ManifestSource:
    """Download the manifest at *url* (http or https), at most MAX_BYTES."""
    url = normalise_url(url)
    shown = display_url(url)
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        raise ManifestSourceError(
            f"Manifest URL must start with http:// or https:// (got {url!r})"
        )
    headers = {"User-Agent": "waybill", "Accept": "text/plain, application/yaml, */*"}
    if token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"
    pinned = _github_commit(url, headers, opener)
    details: dict[str, str] = {}
    if pinned is not None:
        url, details = pinned
    request = urllib.request.Request(url, headers=headers)
    try:
        with opener(request, TIMEOUT_SECONDS) as response:
            data = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        hint = ""
        if e.code in (401, 403, 404) and not token.strip():
            hint = " (a private repository needs the Manifest URL token)"
        raise ManifestSourceError(
            f"Could not download the manifest from {shown}: HTTP {e.code} {e.reason}{hint}"
        ) from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        raise ManifestSourceError(
            f"Could not download the manifest from {shown}: {reason}"
        ) from e
    if len(data) > MAX_BYTES:
        raise ManifestSourceError(
            f"The manifest at {shown} is larger than {MAX_BYTES // (1024 * 1024)} MB"
        )
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ManifestSourceError(f"The manifest at {shown} is not UTF-8 text") from e
    if not text.strip():
        raise ManifestSourceError(f"The manifest at {shown} is empty")
    return ManifestSource(
        text=text,
        origin=shown,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        **details,
    )


def resolve(
    settings: dict[str, Any], opener: Opener = _default_opener
) -> ManifestSource:
    """The manifest text: from manifest_url when set, else from the YAML box."""
    url = settings.get(URL_SETTING) or ""
    if isinstance(url, str) and url.strip():
        token = settings.get(TOKEN_SETTING) or ""
        return fetch(url, token if isinstance(token, str) else "", opener)
    text = settings.get("manifest", "")
    text = text if isinstance(text, str) else ""
    data = text.encode("utf-8")
    return ManifestSource(
        text=text,
        origin="settings",
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def _local(iso: str) -> str:
    """An ISO 8601 time as "YYYY-MM-DD HH:MM" in Dispatcharr's time zone."""
    try:
        value = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return iso
    try:
        from django.utils import timezone as dj_timezone

        value = dj_timezone.localtime(value)
    except Exception:  # noqa: BLE001 - outside Dispatcharr: keep UTC
        pass
    return value.strftime("%Y-%m-%d %H:%M")


def record_applied(
    data_dir: "str | None", source: ManifestSource, now: "datetime | None" = None
) -> bool:
    """Save *source* as the last applied manifest when its content changed.

    Returns True when it was saved, i.e. what the settings page shows changed.
    The date kept is when this version was first applied.
    """
    previous = load_applied(data_dir)
    if previous and previous.get("sha256") == source.sha256:
        return False
    record = {k: v for k, v in asdict(source).items() if k != "text"}
    record["applied_at"] = (now or datetime.now(timezone.utc)).isoformat()
    if not data_dir:
        from django.core.cache import cache

        # shortcut: a Redis restart without persistence forgets it until the
        # next Apply; Dispatcharr 0.34+ keeps it in the data directory instead.
        cache.set(_APPLIED_CACHE_KEY, record, timeout=None)
        return True
    path = os.path.join(data_dir, APPLIED_FILE)
    os.makedirs(data_dir, exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(record, fh)
    os.replace(tmp, path)
    return True


def load_applied(data_dir: "str | None") -> "dict[str, Any] | None":
    if not data_dir:
        try:
            from django.core.cache import cache

            record = cache.get(_APPLIED_CACHE_KEY)
        except Exception:  # noqa: BLE001 - no cache (outside Dispatcharr)
            return None
        return record if isinstance(record, dict) else None
    try:
        with open(os.path.join(data_dir, APPLIED_FILE), encoding="utf-8") as fh:
            record = json.load(fh)
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def describe_applied(record: "dict[str, Any] | None") -> str:
    """One line for the settings page about the last applied manifest."""
    if not record:
        return "Nothing applied yet."
    if record.get("commit"):
        what = (
            f"Commit {record['commit'][:7]} ({_local(record.get('commit_date', ''))}): "
            f"{record.get('commit_message', '')}"
        )
    elif record.get("origin") == "settings":
        what = f"From the plugin settings (sha256 {record.get('sha256', '')[:12]})"
    else:
        what = f"{record.get('origin', '')} (sha256 {record.get('sha256', '')[:12]})"
    text = f"{what}. Applied {_local(record.get('applied_at', ''))}."
    if record.get("view_url"):
        text += f" View it: {record['view_url']}"
    return text
