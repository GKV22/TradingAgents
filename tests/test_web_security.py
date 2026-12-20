"""Local web server: requests from other sites, and policy ids used as file names.

The server has no login. Without these checks a page open in the same browser
could approve a policy (rules that are then added to every prompt) or stop a
run, and a crafted policy id could reach files outside the candidates folder.
"""

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

import web.evaluator as ev
import web.server as server

EVIL = {"Origin": "https://evil.example"}
LOCAL = "http://127.0.0.1:7860"


@pytest.fixture
def client():
    yield TestClient(server.app, base_url=LOCAL)
    server._cancel_flag.clear()


@pytest.fixture
def policy_dirs(tmp_path, monkeypatch):
    cand, pol = tmp_path / "candidates", tmp_path / "policies"
    cand.mkdir()
    pol.mkdir()
    monkeypatch.setattr(ev, "CANDIDATES_DIR", cand)
    monkeypatch.setattr(ev, "POLICIES_DIR", pol)
    (cand / "GOOD-ID-1.yaml").write_text(
        yaml.safe_dump({"policy_id": "GOOD-ID-1", "status": "pending", "rule": "r"}), encoding="utf-8")
    (pol / "KEEP-ME.yaml").write_text(
        yaml.safe_dump({"policy_id": "KEEP-ME", "status": "approved", "rule": "r"}), encoding="utf-8")
    return cand, pol


# ── Requests sent by another site ───────────────────────────────────────────

def test_cross_site_stop_is_refused(client):
    resp = client.post("/api/stop", headers=EVIL)
    assert resp.status_code == 403
    assert not server._cancel_flag.is_set()


def test_cross_site_policy_approval_is_refused(client, policy_dirs):
    cand, pol = policy_dirs
    resp = client.post("/api/policies/GOOD-ID-1/approve", headers=EVIL)
    assert resp.status_code == 403
    assert (cand / "GOOD-ID-1.yaml").exists() and not (pol / "GOOD-ID-1.yaml").exists()


def test_opaque_origin_is_refused(client):
    assert client.post("/api/stop", headers={"Origin": "null"}).status_code == 403


def test_same_origin_post_is_allowed(client, policy_dirs):
    resp = client.post("/api/policies/GOOD-ID-1/approve", headers={"Origin": LOCAL})
    assert resp.status_code == 200
    assert (policy_dirs[1] / "GOOD-ID-1.yaml").exists()


def test_same_origin_with_port_is_allowed():
    # How the app is really opened: http://127.0.0.1:7860 or http://localhost:7860.
    for site in ("http://127.0.0.1:7860", "http://localhost:7860"):
        local = TestClient(server.app, base_url=site)
        assert local.post("/api/stop", headers={"Origin": site}).status_code == 200
    other_port = TestClient(server.app, base_url="http://localhost:7860")
    assert other_port.post("/api/stop", headers={"Origin": "http://localhost:9999"}).status_code == 403
    server._cancel_flag.clear()


def test_post_without_origin_is_allowed(client):
    # curl and scripts send no Origin; only browsers on another site are the risk.
    assert client.post("/api/stop").status_code == 200


def test_vite_dev_origin_allowed_only_in_dev_mode(client, monkeypatch):
    dev = {"Origin": "http://localhost:5173"}
    monkeypatch.delenv("TRADINGAGENTS_WEB_DEV", raising=False)
    assert client.post("/api/stop", headers=dev).status_code == 403
    monkeypatch.setenv("TRADINGAGENTS_WEB_DEV", "1")
    assert client.post("/api/stop", headers=dev).status_code == 200


def test_reads_are_not_blocked_by_origin(client, policy_dirs):
    assert client.get("/api/policies/candidates", headers=EVIL).status_code == 200


# ── Policy id as a file name ────────────────────────────────────────────────

@pytest.mark.parametrize("bad_id", ["../policies/KEEP-ME", "..\\policies\\KEEP-ME",
                                    "good-id-1", "GOOD_ID", "", "A" * 65])
def test_approve_and_reject_refuse_ids_that_are_not_plain_policy_ids(policy_dirs, bad_id):
    cand, pol = policy_dirs
    before = (pol / "KEEP-ME.yaml").read_text(encoding="utf-8")
    assert ev.approve_candidate(bad_id) is False
    assert ev.reject_candidate(bad_id) is False
    assert (pol / "KEEP-ME.yaml").read_text(encoding="utf-8") == before
    assert yaml.safe_load((cand / "GOOD-ID-1.yaml").read_text(encoding="utf-8"))["status"] == "pending"


def test_policy_id_with_path_separator_is_refused_over_http(client, policy_dirs):
    resp = client.post("/api/policies/..%5Cpolicies%5CKEEP-ME/approve")
    assert resp.status_code == 404
    assert (policy_dirs[1] / "KEEP-ME.yaml").exists()


def test_rejected_policy_cannot_be_approved(policy_dirs):
    cand, pol = policy_dirs
    assert ev.reject_candidate("GOOD-ID-1") is True
    assert ev.approve_candidate("GOOD-ID-1") is False
    assert not (pol / "GOOD-ID-1.yaml").exists()


# ── Files outside the page folder ───────────────────────────────────────────

_REPO_FILE = Path(__file__).resolve().parents[1] / "pyproject.toml"


@pytest.mark.parametrize("url", [
    "/" + _REPO_FILE.as_posix(),                       # absolute path, e.g. /C:/Users/...
    "/..%2F..%2F..%2Fpyproject.toml",
    "/..%5C..%5C..%5Cpyproject.toml",
])
def test_files_outside_the_page_folder_are_not_served(client, url):
    resp = client.get(url)
    assert "[build-system]" not in resp.text


def test_page_itself_is_still_served(client):
    if not server._DIST.exists():
        pytest.skip("front end not built")
    resp = client.get("/some/client/route")
    assert resp.status_code == 200
    assert "<html" in resp.text.lower()


# ── Host names (DNS rebinding) ──────────────────────────────────────────────

def test_request_for_an_unknown_host_name_is_refused():
    # A page on evil.test whose name now resolves to 127.0.0.1 sends Host: evil.test,
    # and its Origin matches that host, so an origin check alone lets it through.
    rebound = TestClient(server.app, base_url="http://evil.test:7860")
    assert rebound.get("/api/settings").status_code == 421
    assert rebound.post("/api/stop", headers={"Origin": "http://evil.test:7860"}).status_code == 421
    assert not server._cancel_flag.is_set()


@pytest.mark.parametrize("site", ["http://127.0.0.1:7860", "http://localhost:7860", "http://[::1]:7860"])
def test_local_host_names_are_accepted(site):
    # Exercise the actual Host field, bypassing TestClient's broken IPv6 URL split.
    response = TestClient(server.app, base_url=LOCAL).get(
        "/api/settings", headers={"Host": site.removeprefix("http://")})
    assert response.status_code == 200


def test_extra_host_name_can_be_allowed(monkeypatch):
    lan = TestClient(server.app, base_url="http://192.168.1.20:7860")
    monkeypatch.delenv("TRADINGAGENTS_WEB_ALLOWED_HOSTS", raising=False)
    assert lan.get("/api/settings").status_code == 421
    monkeypatch.setenv("TRADINGAGENTS_WEB_ALLOWED_HOSTS", "192.168.1.20")
    assert lan.get("/api/settings").status_code == 200


def test_pages_cannot_be_framed_by_another_site(client):
    resp = client.get("/api/settings")
    assert resp.headers.get("x-frame-options") == "DENY"
    assert "frame-ancestors 'none'" in resp.headers.get("content-security-policy", "")


# ── Settings ────────────────────────────────────────────────────────────────

def test_settings_post_keeps_only_known_keys(client, tmp_path, monkeypatch):
    path = tmp_path / "web_config.json"
    monkeypatch.setattr(server, "SETTINGS_PATH", path)
    resp = client.post("/api/settings", json={"llm_provider": "openai", "evil_key": "x"},
                       headers={"Origin": LOCAL})
    assert resp.status_code == 200
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == {"llm_provider": "openai"}
