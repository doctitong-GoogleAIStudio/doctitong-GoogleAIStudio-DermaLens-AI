"""Iteration 21 – Rate limit on /api/analyze (ANALYSES_PER_HOUR per hour).

The cap is configurable and these tests take it from the environment rather than
assuming the default of 10: a server raised to 1000 for development would never
reach a hard-coded 10, and the request would fall through the gate into a real
(or failed) analysis instead.

Tests:
1. After seeding the cap in status=200 rows in analysis_logs for user A within
   the last hour, POST /api/analyze -> 429 with the exact detail string.
2. Deleting the rows re-opens the gate for user A (proof-of-open: a 422 validation
   error from an intentionally empty body is enough – do NOT burn a real Gemini call).
3. Isolation: rows for user A must not affect user B.
"""
import os
import time
import uuid
import base64
import requests
import pytest
from datetime import datetime, timedelta, timezone
from pymongo import MongoClient
from bson import ObjectId

from conftest import mark_email_verified, mongo_settings

BASE_URL = os.environ["EXPO_PUBLIC_BACKEND_URL"].rstrip("/")
MONGO_URL = os.environ.get("MONGO_URL", "mongodb://localhost:27017")
DB_NAME = os.environ.get("DB_NAME", "test_database")

# Must match the server's own reading of them (server.py).
ANALYSES_PER_HOUR = int(os.getenv("ANALYSES_PER_HOUR", "10"))
ANALYSES_PER_MONTH = int(os.getenv("ANALYSES_PER_MONTH", "30"))


@pytest.fixture(scope="module")
def db():
    # backend/.env is the source of truth, loaded once in conftest. This used to
    # read "/app/backend/.env" by absolute path, which exists only in the
    # original container -- everywhere else it raised FileNotFoundError here and
    # errored out every test in the class.
    mongo_url, db_name = mongo_settings()
    client = MongoClient(mongo_url)
    yield client[db_name]
    client.close()


def _signup(email_suffix: str):
    # uuid4, not a timestamp: xdist workers starting in the same second would
    # otherwise pick the same address and the loser would hit the unique index.
    email = f"TEST_rl_{email_suffix}_{uuid.uuid4().hex[:12]}@example.com"
    r = requests.post(
        f"{BASE_URL}/api/auth/signup",
        json={"full_name": "TEST Rate Limit", "email": email, "password": "secret123"},
        timeout=30,
    )
    assert r.status_code == 201, r.text
    data = r.json()
    # The /api/analyze verification gate sits in front of the rate limiter, so an
    # unconfirmed account gets 403 and never reaches the 429 this suite is about.
    mark_email_verified(email)
    return data["access_token"], data["user"]["id"], email


@pytest.fixture(scope="module")
def user_a():
    token, uid, email = _signup("a")
    return {"token": token, "id": uid, "email": email}


@pytest.fixture(scope="module")
def user_b():
    token, uid, email = _signup("b")
    return {"token": token, "id": uid, "email": email}


def _seed_logs(db, user_id: str, n: int, created_at=None):
    now = created_at or datetime.now(timezone.utc)
    docs = [
        {
            "principal_kind": "user",
            "user_id": user_id,
            "activation_device_id": None,
            "image_count": 1,
            "latency_ms": 100,
            "status": 200,
            "model": "gemini-3.1-pro-preview",
            "created_at": now,
            "_test_seed": True,
        }
        for _ in range(n)
    ]
    db.analysis_logs.insert_many(docs)


def _clean_logs(db, user_id: str):
    db.analysis_logs.delete_many({"user_id": user_id, "_test_seed": True})


# tiny valid 1x1 jpeg to satisfy validators (still costs a gemini call if it goes through
# — but we only send this when the gate is CLOSED, so it will 429 before Gemini is called)
TINY_JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/"
    "2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAABAAEDASIAAhEBAxEB/8QAHwAAAQUB"
    "AQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJico"
    "KSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2u"
    "Hi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEI"
    "FEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqK"
    "mqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD3+iiigD//2Q=="
)


class TestRateLimit:
    def test_signup_ok(self, user_a):
        assert user_a["id"]
        assert user_a["token"]

    @pytest.mark.skipif(
        ANALYSES_PER_HOUR > 5000,
        reason=f"ANALYSES_PER_HOUR={ANALYSES_PER_HOUR} is too high to seed up to",
    )
    def test_hits_limit_at_configured_cap(self, db, user_a):
        _clean_logs(db, user_a["id"])
        _seed_logs(db, user_a["id"], ANALYSES_PER_HOUR)
        r = requests.post(
            f"{BASE_URL}/api/analyze",
            headers={"Authorization": f"Bearer {user_a['token']}"},
            json={"images": [{"mimeType": "image/jpeg", "data": TINY_JPEG_B64}]},
            timeout=30,
        )
        assert r.status_code == 429, f"Expected 429, got {r.status_code}: {r.text}"
        detail = r.json().get("detail", "")
        assert detail == (
            f"You have reached the limit of {ANALYSES_PER_HOUR} analyses per hour. "
            "Please try again later."
        ), detail
        _clean_logs(db, user_a["id"])

    def test_gate_reopens_after_cleanup(self, db, user_a):
        _clean_logs(db, user_a["id"])
        # send an INVALID body → 422 (validation) proves rate-limit gate is OPEN
        # without burning a real Gemini call.
        r = requests.post(
            f"{BASE_URL}/api/analyze",
            headers={"Authorization": f"Bearer {user_a['token']}"},
            json={"images": []},  # min_length=1 → validation error
            timeout=30,
        )
        assert r.status_code == 422, f"Expected 422 (gate open), got {r.status_code}: {r.text}"

    def test_isolation_user_b_not_limited(self, db, user_a, user_b):
        # Re-seed A to the cap
        _clean_logs(db, user_a["id"])
        _clean_logs(db, user_b["id"])
        _seed_logs(db, user_a["id"], ANALYSES_PER_HOUR)
        # user B should NOT be rate-limited
        r = requests.post(
            f"{BASE_URL}/api/analyze",
            headers={"Authorization": f"Bearer {user_b['token']}"},
            json={"images": []},
            timeout=30,
        )
        assert r.status_code != 429, f"User B was rate-limited: {r.status_code} {r.text}"
        # 422 is the expected gate-open signal
        assert r.status_code == 422, r.text
        _clean_logs(db, user_a["id"])

    def test_indexes_exist(self, db):
        idx = db.analysis_logs.index_information()
        keys = [tuple(v["key"]) for v in idx.values()]
        assert (("user_id", 1), ("created_at", -1)) in keys, keys
        assert (("activation_device_id", 1), ("created_at", -1)) in keys, keys

class TestMonthlyCap:
    """The monthly ceiling, which is a different query from the hourly one.

    Worth its own test because that query sits ahead of the paywall AND ahead of
    the GEMINI_API_KEY check, so anything broken in it takes down every analysis
    by a user without credits -- including the free one. A NameError lived there
    undetected precisely because no test reached it: the environment that ran
    the suite had ANALYSES_PER_MONTH=0, which skips the branch, and every test
    that drives a successful analysis is skipped without an API key.
    """

    @pytest.mark.skipif(
        ANALYSES_PER_MONTH <= 0,
        reason="ANALYSES_PER_MONTH is 0, so the monthly ceiling is disabled here",
    )
    @pytest.mark.skipif(
        ANALYSES_PER_MONTH > 5000,
        reason=f"ANALYSES_PER_MONTH={ANALYSES_PER_MONTH} is too high to seed up to",
    )
    def test_hits_monthly_cap(self, db, user_a):
        now = datetime.now(timezone.utc)
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        if now - month_start < timedelta(hours=2):
            pytest.skip("too close to the start of the month to seed outside the hourly window")

        # Dated outside the last hour on purpose: the hourly gate is checked
        # first, so recent rows would answer with the hourly message instead and
        # the monthly query would never run.
        stamp = now - timedelta(hours=2)
        _clean_logs(db, user_a["id"])
        _seed_logs(db, user_a["id"], ANALYSES_PER_MONTH, created_at=stamp)
        try:
            r = requests.post(
                f"{BASE_URL}/api/analyze",
                headers={"Authorization": f"Bearer {user_a['token']}"},
                json={"images": [{"mimeType": "image/jpeg", "data": TINY_JPEG_B64}]},
                timeout=30,
            )
            assert r.status_code == 429, f"Expected 429, got {r.status_code}: {r.text[:300]}"
            detail = r.json().get("detail", "")
            assert f"all {ANALYSES_PER_MONTH} analyses included this month" in detail, detail
        finally:
            _clean_logs(db, user_a["id"])
