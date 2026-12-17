"""
End-to-end tests for the export API and export UI workflows (proposal #5).

Covers, against a live test server:
- ``GET /api/export/lift`` single-XML and dual-file ZIP exports
- ``POST /api/export/markdown`` / ``POST /api/export/html`` plus the
  download round trip through ``GET /api/export/download/<filename>``
- The informational GET endpoints for both formats
- ``GET /api/search/export`` (JSON, CSV, validation errors)
- UI flows: the ``/export`` options page, the ``/export/lift`` ZIP and the
  ``/export/html`` / ``/export/markdown`` download pages

Design notes:
- API-level tests via ``requests`` against ``flask_test_server`` (same
  pattern as test_merge_split_e2e.py / test_user_management_e2e.py);
  the export surface carries no auth decorators, so no login fixture is
  needed and every test exercises exactly the code path a browser hits.
- Download payloads are parsed in memory (``io.BytesIO`` + ``zipfile``)
  so no temp files are left behind.
- Export files land in the server's ``instance/exports`` directory; the
  download endpoint resolves the same directory, which is what the
  round-trip tests assert.
"""

import io
import zipfile

import pytest
import requests

pytestmark = pytest.mark.integration


def _base_url(flask_test_server):
    """flask_test_server returns a base URL string (some variants a tuple)."""
    if isinstance(flask_test_server, tuple):
        return flask_test_server[0]
    return flask_test_server


def _content_disposition(resp):
    return resp.headers.get("Content-Disposition", "")


def _is_zip(resp):
    return zipfile.is_zipfile(io.BytesIO(resp.content))


@pytest.fixture(scope="function")
def api(flask_test_server):
    """Plain (unauthenticated) requests session bound to the test server."""
    return _base_url(flask_test_server), requests.Session()


# ---------------------------------------------------------------------------
# LIFT export
# ---------------------------------------------------------------------------


class TestLiftExportApi:
    def test_lift_export_single_xml(self, api):
        base, s = api
        resp = s.get(f"{base}/api/export/lift")
        assert resp.status_code == 200, resp.text[:300]
        assert resp.headers.get("Content-Type", "").startswith(
            "application/xml"
        ), resp.headers.get("Content-Type")
        assert resp.text.lstrip().startswith("<?xml version=")
        assert "<lift" in resp.text
        assert "attachment" in _content_disposition(resp)
        assert ".lift" in _content_disposition(resp)

    def test_lift_export_dual_zip(self, api):
        base, s = api
        resp = s.get(f"{base}/api/export/lift", params={"dual_file": "true"})
        assert resp.status_code == 200, resp.text[:300]
        assert "application/zip" in resp.headers.get("Content-Type", ""), (
            resp.headers.get("Content-Type")
        )
        assert _is_zip(resp), "dual export must be a real ZIP archive"
        names = zipfile.ZipFile(io.BytesIO(resp.content)).namelist()
        assert any(n.endswith(".lift") for n in names), names

    def test_lift_export_ui_route_zip(self, api):
        """The navbar's 'Export to LIFT' link always produces the dual ZIP."""
        base, s = api
        resp = s.get(f"{base}/export/lift")
        assert resp.status_code == 200, resp.text[:300]
        assert _is_zip(resp), resp.headers.get("Content-Type")
        assert "attachment" in _content_disposition(resp)
        names = zipfile.ZipFile(io.BytesIO(resp.content)).namelist()
        assert any(n.endswith(".lift") for n in names), names


# ---------------------------------------------------------------------------
# HTML / Markdown POST exports + download round trip
# ---------------------------------------------------------------------------


class TestHtmlMarkdownExportApi:
    def test_markdown_export_post_and_download_roundtrip(self, api):
        base, s = api
        title = "E2E Export Roundtrip"
        resp = s.post(
            f"{base}/api/export/markdown",
            json={"title": title},
        )
        assert resp.status_code == 200, resp.text[:300]
        body = resp.json()
        assert body["success"] is True
        assert "Markdown export completed successfully" in body["message"]
        filename = body["filename"]
        assert filename.endswith(".md")

        dl = s.get(f"{base}/api/export/download/{filename}")
        assert dl.status_code == 200, dl.text[:300]
        assert "text/markdown" in dl.headers.get("Content-Type", "")
        text = dl.text
        assert text.startswith("---"), "markdown export must have YAML frontmatter"
        assert f'title: "{title}"' in text

    def test_html_export_post_and_download(self, api):
        base, s = api
        resp = s.post(
            f"{base}/api/export/html",
            json={"title": "E2E HTML Export"},
        )
        assert resp.status_code == 200, resp.text[:300]
        body = resp.json()
        assert body["success"] is True
        assert "HTML export completed successfully" in body["message"]
        assert body.get("result_path")
        filename = body["filename"]
        assert filename

        dl = s.get(f"{base}/api/export/download/{filename}")
        assert dl.status_code == 200, dl.text[:300]

    def test_info_endpoints(self, api):
        base, s = api
        for fmt in ("markdown", "html"):
            resp = s.get(f"{base}/api/export/{fmt}")
            assert resp.status_code == 200, (fmt, resp.text[:200])
            info = resp.json()
            assert info["method"] == "POST", (fmt, info)
            assert info.get("name") and info.get("description"), (fmt, info)
            assert info.get("parameters"), (fmt, info)

    def test_download_missing_file_404(self, api):
        base, s = api
        resp = s.get(f"{base}/api/export/download/definitely_missing_xyz_987.md")
        assert resp.status_code == 404
        body = resp.json()
        assert body["success"] is False
        assert body["message"] == "File not found"

    def test_download_path_traversal_rejected(self, api):
        """Encoded traversal must not escape the exports directory."""
        base, s = api
        for evil in ("..%2F..%2Fauth_service.py", "%2e%2e%2fconfig.py"):
            resp = s.get(f"{base}/api/export/download/{evil}")
            assert resp.status_code in (400, 404), (evil, resp.status_code)
            assert b"SECRET" not in resp.content


# ---------------------------------------------------------------------------
# Search-results export API
# ---------------------------------------------------------------------------


class TestSearchExportApi:
    def test_search_export_json(self, api):
        base, s = api
        resp = s.get(
            f"{base}/api/search/export",
            params={"q": "cat", "format": "json"},
        )
        assert resp.status_code == 200, resp.text[:300]
        assert "application/json" in resp.headers.get("Content-Type", "")
        data = resp.json()
        assert isinstance(data, list), "JSON export must be a list of entries"
        assert "attachment" in _content_disposition(resp)
        assert "search-results.json" in _content_disposition(resp)

    def test_search_export_csv(self, api):
        base, s = api
        resp = s.get(
            f"{base}/api/search/export",
            params={"q": "cat", "format": "csv"},
        )
        assert resp.status_code == 200, resp.text[:300]
        assert "text/csv" in resp.headers.get("Content-Type", "")
        first_line = resp.text.splitlines()[0] if resp.text else ""
        assert first_line.startswith("id,headword"), first_line
        assert "attachment" in _content_disposition(resp)
        assert "search-results.csv" in _content_disposition(resp)

    def test_search_export_missing_query_400(self, api):
        base, s = api
        resp = s.get(f"{base}/api/search/export")
        assert resp.status_code == 400
        assert resp.json()["error"] == "Query parameter is required and cannot be empty"
        resp = s.get(f"{base}/api/search/export", params={"q": ""})
        assert resp.status_code == 400
        assert resp.json()["error"] == "Query parameter is required and cannot be empty"

    def test_search_export_bad_format_400(self, api):
        base, s = api
        resp = s.get(f"{base}/api/search/export", params={"q": "cat", "format": "pdf"})
        assert resp.status_code == 400
        assert resp.json()["error"] == "Format must be csv or json"


# ---------------------------------------------------------------------------
# UI export flows
# ---------------------------------------------------------------------------


class TestExportUiFlows:
    def test_export_options_page(self, api):
        base, s = api
        resp = s.get(f"{base}/export")
        assert resp.status_code == 200, resp.text[:300]
        html = resp.text.lower()
        assert "lift" in html
        assert "html" in html
        assert "markdown" in html

    def test_export_html_ui_download_page(self, api):
        base, s = api
        resp = s.get(f"{base}/export/html", params={"title": "E2E UI Export"})
        assert resp.status_code == 200, resp.text[:300]
        assert resp.text.startswith("<!DOCTYPE html>") or "<html" in resp.text.lower()
        assert "/export/download/" in resp.text
        # The download page links the generated file; the title is not echoed.
        assert "dictionary_export_" in resp.text

    def test_export_markdown_ui_download_page(self, api):
        base, s = api
        resp = s.get(f"{base}/export/markdown", params={"title": "E2E UI MD"})
        assert resp.status_code == 200, resp.text[:300]
        assert "/export/download/" in resp.text
        assert "dictionary_export_" in resp.text