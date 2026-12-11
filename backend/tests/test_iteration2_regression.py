"""Iteration 2 regression: quick 200-checks on the backend endpoints.
- POST /api/auth/login (test1@example.com / secret123)
- GET  /api/auth/me

The device-activation and offline-key-generator checks that used to live here
went with the feature itself. That the routes stay gone is asserted in
test_iteration18_analyze_security.py.
"""
import os
from pathlib import Path

import pytest
import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / "frontend" / ".env")
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

BASE_URL = os.environ["EXPO_PUBLIC_BACKEND_URL"].rstrip("/")
API = f"{BASE_URL}/api"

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
