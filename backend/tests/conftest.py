"""Shared setup for the backend suites, which all run against a LIVE server.

There is no ASGI test client here: every suite talks to the backend over HTTP
(EXPO_PUBLIC_BACKEND_URL) and to its database over pymongo. Two things have to
be true before any of them can pass, and until now neither was arranged
anywhere -- these suites were written inside a container that happened to
provide both:

  * The environment has to be loaded. Several suites read os.environ at import
    time, which only worked because some *other* suite had already called
    load_dotenv() earlier in collection. Doing it here makes it explicit and
    independent of collection order.

  * The seed account has to exist. Five suites log in as SEED_EMAIL instead of
    signing up, so against a database that has never seen it they fail with 401
    and take every dependent fixture down with them. `seed_account` creates it
    on demand, which is what makes the suite runnable against a fresh Mongo.

`requires_gemini` marks the tests that need a real analysis: /api/analyze
answers 500 when GEMINI_API_KEY is unset (server.py), so they cannot pass on a
server without a key -- and when they can, each one spends real money.
"""
import os
from pathlib import Path

import pytest
import requests
from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND_DIR.parent / "frontend" / ".env")
load_dotenv(BACKEND_DIR / ".env")

BASE_URL = os.environ.get("EXPO_PUBLIC_BACKEND_URL", "http://localhost:8000").rstrip("/")

SEED_EMAIL = "test1@example.com"
SEED_PASSWORD = "secret123"
SEED_NAME = "Test One"


def mongo_settings():
    """MONGO_URL and DB_NAME as the backend itself resolves them.

    Suites used to read "/app/backend/.env" by absolute path, which exists only
    in the original container -- on any other machine it raised
    FileNotFoundError while collecting.
    """
    return (
        os.environ.get("MONGO_URL", "mongodb://localhost:27017"),
        os.environ.get("DB_NAME", "test_database"),
    )


def _gemini_configured() -> bool:
    """Ask the server whether it holds an API key, rather than guessing locally.

    The backend under test is not necessarily this machine's .env, so /api/health
    is the only authority. An unreachable server counts as not configured: the
    tests that need one then skip instead of failing with a connection error.
    """
    try:
        r = requests.get(f"{BASE_URL}/api/health", timeout=10)
    except requests.RequestException:
        return False
    if r.status_code != 200:
        return False
    return bool(r.json().get("checks", {}).get("gemini_key"))


GEMINI_CONFIGURED = _gemini_configured()

requires_gemini = pytest.mark.skipif(
    not GEMINI_CONFIGURED,
    reason="backend reports no GEMINI_API_KEY (or is unreachable): /api/analyze "
           "answers 500, and a real analysis costs money",
)


def mark_email_verified(email: str) -> None:
    """Confirm an address directly in the database.

    The real flow needs a mail provider and a link opened in a browser, neither
    of which a test can drive. Suites that need an account to get past the
    /api/analyze verification gate (REQUIRE_EMAIL_VERIFICATION) use this.
    """
    from pymongo import MongoClient

    mongo_url, db_name = mongo_settings()
    client = MongoClient(mongo_url)
    try:
        client[db_name].users.update_one(
            {"email": email.strip().lower()},
            {"$set": {"email_verified": True}},
        )
    finally:
        client.close()


@pytest.fixture(scope="session", autouse=True)
def seed_account():
    """Ensure SEED_EMAIL exists and is confirmed, for the suites that expect it.

    Idempotent: signup answers 201 the first time and 4xx once the account is
    there, and both are fine. Failures are swallowed on purpose -- a backend
    that is down should be reported by the tests that actually need it, not by
    an autouse fixture that would error out the whole run including the unit
    tests that need no server at all.
    """
    try:
        requests.post(
            f"{BASE_URL}/api/auth/signup",
            json={"full_name": SEED_NAME, "email": SEED_EMAIL, "password": SEED_PASSWORD},
            timeout=15,
        )
        mark_email_verified(SEED_EMAIL)
    except Exception:
        pass
    return {"email": SEED_EMAIL, "password": SEED_PASSWORD}
