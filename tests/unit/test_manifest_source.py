"""manifest_url: downloading the manifest instead of reading the YAML box."""

from __future__ import annotations

import io
import urllib.error

import pytest

from src import manifest_source as ms


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _opener(body: bytes = b"kind: WaybillConfig\n", error: Exception | None = None):
    seen: dict = {}

    def opener(request, timeout):
        seen["url"] = request.full_url
        seen["headers"] = dict(request.header_items())
        seen["timeout"] = timeout
        if error is not None:
            raise error
        return _Response(body)

    return opener, seen


def test_settings_box_when_no_url() -> None:
    source = ms.resolve({"manifest": "kind: x", "manifest_url": "  "})
    assert source.text == "kind: x"
    assert source.describe() == "Manifest: from the plugin settings"


def test_url_wins_over_box() -> None:
    opener, seen = _opener(b"\xef\xbb\xbfkind: WaybillConfig\n")
    source = ms.resolve(
        {"manifest": "ignored", "manifest_url": "https://example.com/w.yaml"}, opener
    )
    assert source.text == "kind: WaybillConfig\n"  # BOM dropped
    assert seen["url"] == "https://example.com/w.yaml"
    assert "Authorization" not in seen["headers"]
    assert seen["timeout"] == ms.TIMEOUT_SECONDS
    assert source.describe().startswith(
        "Manifest: downloaded from https://example.com/w.yaml ("
    )
    assert len(source.sha256) == 64


def test_token_is_sent_as_bearer() -> None:
    opener, seen = _opener()
    ms.resolve(
        {"manifest_url": "https://example.com/w.yaml", "manifest_url_token": " abc "},
        opener,
    )
    assert seen["headers"]["Authorization"] == "Bearer abc"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (
            "https://github.com/me/repo/blob/main/dir/w.yaml",
            "https://raw.githubusercontent.com/me/repo/main/dir/w.yaml",
        ),
        (
            "https://github.com/me/repo/raw/0123abc/w.yaml",
            "https://raw.githubusercontent.com/me/repo/0123abc/w.yaml",
        ),
        (
            "https://raw.githubusercontent.com/me/repo/main/w.yaml",
            "https://raw.githubusercontent.com/me/repo/main/w.yaml",
        ),
    ],
)
def test_github_links_become_raw(given: str, expected: str) -> None:
    assert ms.normalise_url(given) == expected


def test_log_hides_credentials_and_query() -> None:
    opener, _ = _opener()
    source = ms.fetch(
        "https://user:pw@example.com:8443/w.yaml?token=s3cret#x", opener=opener
    )
    assert source.origin == "https://example.com:8443/w.yaml"
    assert "s3cret" not in source.describe() and "pw" not in source.describe()


def test_rejects_other_schemes() -> None:
    with pytest.raises(ms.ManifestSourceError, match="http:// or https://"):
        ms.fetch("file:///etc/passwd")


def test_http_error_hints_at_token() -> None:
    opener, _ = _opener(
        error=urllib.error.HTTPError("https://x/w.yaml", 404, "Not Found", {}, None)
    )
    with pytest.raises(ms.ManifestSourceError, match="HTTP 404 Not Found .*token"):
        ms.fetch("https://x/w.yaml", opener=opener)


def test_network_error() -> None:
    opener, _ = _opener(error=urllib.error.URLError("timed out"))
    with pytest.raises(ms.ManifestSourceError, match="Could not download .*timed out"):
        ms.fetch("https://x/w.yaml", opener=opener)


def test_too_large(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ms, "MAX_BYTES", 10)
    opener, _ = _opener(b"x" * 11)
    with pytest.raises(ms.ManifestSourceError, match="larger than"):
        ms.fetch("https://x/w.yaml", opener=opener)


@pytest.mark.parametrize(
    ("body", "match"), [(b"  \n", "empty"), (b"\xff\xfe", "UTF-8")]
)
def test_empty_or_binary(body: bytes, match: str) -> None:
    opener, _ = _opener(body)
    with pytest.raises(ms.ManifestSourceError, match=match):
        ms.fetch("https://x/w.yaml", opener=opener)


def _github_opener(api_body: bytes | Exception):
    urls: list[str] = []

    def opener(request, timeout):
        urls.append(request.full_url)
        if "api.github.com" in request.full_url:
            if isinstance(api_body, Exception):
                raise api_body
            return _Response(api_body)
        return _Response(b"kind: WaybillConfig\n")

    return opener, urls


_COMMIT = (
    b'[{"sha": "e85c1e1aaaabbbbccccddddeeeeffff00001111", "commit": {'
    b'"message": "Order feeds by quality\\n\\nDetails", '
    b'"committer": {"date": "2026-12-02T23:45:10Z"}}}]'
)


def test_github_raw_url_is_pinned_to_its_last_commit() -> None:
    opener, urls = _github_opener(_COMMIT)
    source = ms.fetch(
        "https://raw.githubusercontent.com/me/repo/refs/heads/main/dir/w%20x.yaml",
        opener=opener,
    )
    assert urls[0] == (
        "https://api.github.com/repos/me/repo/commits?"
        "sha=main&path=dir%2Fw+x.yaml&per_page=1"
    )
    assert urls[1] == (
        "https://raw.githubusercontent.com/me/repo/"
        "e85c1e1aaaabbbbccccddddeeeeffff00001111/dir/w%20x.yaml"
    )
    assert source.commit_message == "Order feeds by quality"
    assert source.view_url.startswith("https://github.com/me/repo/blob/e85c1e1")
    assert "commit e85c1e1 (2026-12-02 23:45): Order feeds by quality" in (
        source.describe()
    )


@pytest.mark.parametrize("api_body", [b"[]", b"not json", OSError("down")])
def test_commit_lookup_failure_downloads_as_before(api_body) -> None:
    opener, urls = _github_opener(api_body)
    url = "https://raw.githubusercontent.com/me/repo/main/w.yaml"
    source = ms.fetch(url, opener=opener)
    assert urls[-1] == url
    assert source.commit == ""
    assert source.text == "kind: WaybillConfig\n"


def test_record_applied_keeps_first_apply_of_each_version(tmp_path) -> None:
    from datetime import datetime, timezone

    first = ms.ManifestSource(text="a", origin="settings", sha256="1" * 64)
    t1 = datetime(2026, 12, 3, 0, 10, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 3, 0, 15, tzinfo=timezone.utc)
    assert ms.describe_applied(ms.load_applied(str(tmp_path))) == "Nothing applied yet."
    assert ms.record_applied(str(tmp_path), first, t1) is True
    assert ms.record_applied(str(tmp_path), first, t2) is False
    record = ms.load_applied(str(tmp_path))
    assert "text" not in record
    assert ms.describe_applied(record) == (
        "From the plugin settings (sha256 111111111111). Applied 2026-12-03 00:10."
    )
    second = ms.ManifestSource(
        text="b",
        origin="https://x",
        sha256="2" * 64,
        commit="abcdef0123",
        commit_date="2026-12-02T23:45:10Z",
        commit_message="Msg",
        view_url="https://github.com/me/repo/blob/abcdef0123/w.yaml",
    )
    assert ms.record_applied(str(tmp_path), second, t2) is True
    assert ms.describe_applied(ms.load_applied(str(tmp_path))) == (
        "Commit abcdef0 (2026-12-02 23:45): Msg. Applied 2026-12-03 00:15. "
        "View it: https://github.com/me/repo/blob/abcdef0123/w.yaml"
    )
