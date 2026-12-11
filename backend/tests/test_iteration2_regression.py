"""Iteration 2 regression: quick 200-checks on the 4 backend endpoints.
- POST /api/auth/login (test1@example.com / secret123)
- GET  /api/auth/me
- POST /api/device/request-activation
- GET  /api/activation-tool (HTML content + key parity for known device)
"""
import os
import sys
import hmac
import hashlib
from pathlib import Path

import pytest
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / "frontend" / ".env")
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

BASE_URL = os.environ["EXPO_PUBLIC_BACKEND_URL"].rstrip("/")
API = f"{BASE_URL}/api"
ACTIVATION_SECRET = os.environ["ACTIVATION_SECRET"]

S = requests.Session()
S.headers.update({"Content-Type": "application/json"})


@pytest.fixture(scope="module")
def token():
    r = S.post(f"{API}/auth/login", json={"email": "test1@example.com", "password": "secret123"}, timeout=30)
    assert r.status_code == 200, f"login failed: {r.status_code} {r.text}"
    j = r.json()
    assert "access_token" in j
    assert j["user"]["email"].lower() == "test1@example.com"
    return j["access_token"]


def test_login_regression():
    r = S.post(f"{API}/auth/login", json={"email": "test1@example.com", "password": "secret123"})
    assert r.status_code == 200
    j = r.json()
    assert j["token_type"] == "bearer"
    assert "password_hash" not in j["user"]


def test_me_regression(token):
    r = S.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    j = r.json()
    assert j["email"] == "test1@example.com"
    assert "password_hash" not in j
    assert "id" in j and "full_name" in j


def test_request_activation_regression(token):
    r = S.post(
        f"{API}/device/request-activation",
        json={"device_id": "1FE4-820B-D0DF"},
        headers={"Authorization": f"Bearer {token}"},
        timeout=45,
    )
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["status"] in {"sent", "recorded"}
    assert "emailed" in j


def test_activation_tool_html_regression():
    r = S.get(f"{API}/activation-tool")
    assert r.status_code == 200
    html = r.text
    assert "Offline Activation Generator" in html
    assert "sha256" in html.lower()
    # The correct secret is embedded (needed for offline generation)
    assert ACTIVATION_SECRET in html


def test_activation_tool_key_derivation_parity():
    """The documented algorithm must agree with the one the server accepts.

    This used to assert a fixed key ("96CD-C305-CAED-0551" for device
    1FE4-820B-D0DF). That constant is an HMAC under one deployment's
    ACTIVATION_SECRET, so the test could only ever pass on that one server and
    failed everywhere else -- and it published a valid (device id, key) pair for
    that secret into the repository, which is the one thing an activation key is
    supposed to be hard to obtain.

    What is actually worth pinning is parity: the derivation written out here --
    the same one the offline tool's HTML implements -- has to produce exactly
    what server.make_activation_key() produces, whatever the secret is. An
    end-to-end check that the server really honours such a key lives in
    test_iteration9_device_activation.py.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from server import make_activation_key

    for did in ("1FE4-820B-D0DF", "AAAA-BBBB-CCCC", "TESTDEVICE-1234"):
        d = hmac.new(ACTIVATION_SECRET.encode(), did.strip().upper().encode(),
                     hashlib.sha256).hexdigest()[:16].upper()
        key = "-".join(d[i:i + 4] for i in range(0, 16, 4))

        assert key == make_activation_key(did), f"derivation diverged for {did}"
        # Shape the app's input field and the offline tool both assume.
        assert len(key) == 19 and key.count("-") == 3
        assert all(c in "0123456789ABCDEF" for c in key.replace("-", ""))
