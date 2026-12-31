"""The installable-app (PWA) parts of the web tool."""

import json
import re
import struct

import pytest

from webapp.app import create_app


@pytest.fixture
def client(tmp_path):
    return create_app(data_dir=tmp_path).test_client()


def test_manifest_icons_and_shortcuts_exist(client):
    resp = client.get("/manifest.webmanifest")
    assert resp.mimetype == "application/manifest+json"
    m = json.loads(resp.data)
    assert m["display"] == "standalone" and m["start_url"] == "/"
    for icon in m["icons"]:
        data = client.get(icon["src"]).data
        assert "%dx%d" % struct.unpack(">II", data[16:24]) == icon["sizes"]
    assert {i["purpose"] for i in m["icons"]} == {"any", "maskable"}
    for s in m["shortcuts"]:
        assert client.get(s["url"]).status_code == 200


def test_service_worker_covers_the_site_and_its_files_exist(client):
    resp = client.get("/sw.js")
    assert resp.mimetype == "text/javascript" and resp.headers["Cache-Control"] == "no-cache"
    shell = re.search(r"const SHELL = \[(.*?)\];", resp.text, re.S)[1]
    paths = re.findall(r'"([^"]+)"', shell) + ["/offline"]
    # One missing file would stop the whole service worker from installing.
    assert all(client.get(p).status_code == 200 for p in paths)


def test_pages_link_the_app_parts(client):
    html = client.get("/convert").text
    assert 'rel="manifest"' in html and "app.js" in html
    assert re.search(r'href="/convert" aria-current="page"', html)
    assert "status-badge" not in client.get("/offline").text
