"""Iteration 23 – Email verification: the flag, the resend endpoint, the link.

Runs against the live backend like the other iteration suites.

1. email_verified is reported by /auth/signup, /auth/login and /auth/me, and is
   False on a fresh account. An account predating the feature (no such field at
   all) reports True, so it is grandfathered in rather than locked out.
2. POST /auth/resend-verification: 401 without a token; "already_verified"
   short-circuits without issuing a token; a fresh link replaces the previous
   one so only ever one is live.
3. GET /auth/verify-email: missing, unknown, expired and replayed tokens are all
   refused with 400 and an HTML page, and change nothing; a good token confirms
   the address once, answers 200, and is then consumed.
4. The /api/analyze gate refuses an unconfirmed account with 403 and
   X-Error-Code: email_not_verified, which is what the app branches on (403
   alone is ambiguous -- an unactivated device gets one too).

ON MAIL CONFIGURATION: issue_email_verification() returns early, writing no row
at all, unless PUBLIC_BASE_URL is set AND an email provider is configured. The
tests therefore ask the server what happened (`sent`) and skip the row
assertions when it cannot send, rather than assuming either way. Tests that need
a token to exist create it directly, which needs no mail provider.

ON COST: the analyze gate is only exercised on the REFUSAL path, which returns
before any Gemini call. The pass-through case is deliberately not tested -- it
would spend a real analysis on every run.
"""
import base64
import hashlib
import io
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import requests
from PIL import Image
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / "frontend" / ".env")
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

BASE_URL = os.environ["EXPO_PUBLIC_BACKEND_URL"].rstrip("/")
API = f"{BASE_URL}/api"
PASSWORD = "secret123"

VERIFICATION_ENFORCED = os.getenv("REQUIRE_EMAIL_VERIFICATION", "false").strip().lower() in ("1", "true", "yes")


@pytest.fixture(scope="module")
def db():
    from pymongo import MongoClient

    client = MongoClient(os.environ["MONGO_URL"])
    yield client[os.environ["DB_NAME"]]
    client.close()


def _signup(tag: str):
    """A fresh account. email_verified is False on the server at this point."""
    email = f"TEST_verify_{tag}_{int(time.time() * 1000)}@example.com".lower()
    r = requests.post(
        f"{API}/auth/signup",
        json={"full_name": "TEST Verify", "email": email, "password": PASSWORD},
        timeout=30,
    )
    assert r.status_code == 201, r.text
    j = r.json()
    return email, j["access_token"], j["user"]["id"], j


def _auth(token: str):
    return {"Authorization": f"Bearer {token}"}


def _hash_token(token: str) -> str:
    """Must match _hash_token in server.py -- tokens are stored hashed."""
    return hashlib.sha256(token.encode()).hexdigest()


def _put_token(db, user_id: str, token: str, *, hours: float = 48.0):
    """Plant a verification token directly, so the link can be tested without a
    mail provider. Mirrors what issue_email_verification writes."""
    db.email_verifications.delete_many({"user_id": user_id})
    db.email_verifications.insert_one({
        "user_id": user_id,
        "token_hash": _hash_token(token),
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=hours),
        "created_at": datetime.now(timezone.utc),
    })


def _is_verified(db, user_id: str) -> bool:
    from bson import ObjectId

    doc = db.users.find_one({"_id": ObjectId(user_id)}, {"email_verified": 1})
    assert doc is not None
    return bool(doc.get("email_verified", True))


def _set_verified(db, user_id: str, value: bool):
    from bson import ObjectId

    db.users.update_one({"_id": ObjectId(user_id)}, {"$set": {"email_verified": value}})


def _jpeg_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (180, 100, 90)).save(buf, format="JPEG", quality=70)
    return base64.b64encode(buf.getvalue()).decode()


class TestVerifiedFlagOnAuthResponses:
    """The app cannot prompt for confirmation unless the API says it is needed."""

    def test_signup_reports_unverified(self):
        _, _, _, body = _signup("signupflag")
        assert body["user"]["email_verified"] is False, body

    def test_login_reports_the_flag(self, db):
        email, _, user_id, _ = _signup("loginflag")
        r = requests.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD}, timeout=30)
        assert r.status_code == 200, r.text
        assert r.json()["user"]["email_verified"] is False

        _set_verified(db, user_id, True)
        r = requests.post(f"{API}/auth/login", json={"email": email, "password": PASSWORD}, timeout=30)
        assert r.json()["user"]["email_verified"] is True

    def test_me_reports_the_flag(self, db):
        _, token, user_id, _ = _signup("meflag")
        r = requests.get(f"{API}/auth/me", headers=_auth(token), timeout=30)
        assert r.status_code == 200, r.text
        assert r.json()["email_verified"] is False

        _set_verified(db, user_id, True)
        r = requests.get(f"{API}/auth/me", headers=_auth(token), timeout=30)
        assert r.json()["email_verified"] is True

    def test_account_predating_the_feature_is_grandfathered(self, db):
        """Older rows have no email_verified field. They must read as verified,
        or an existing user would be locked out by a flag they never saw."""
        from bson import ObjectId

        _, token, user_id, _ = _signup("legacyrow")
        db.users.update_one({"_id": ObjectId(user_id)}, {"$unset": {"email_verified": ""}})
        r = requests.get(f"{API}/auth/me", headers=_auth(token), timeout=30)
        assert r.status_code == 200, r.text
        assert r.json()["email_verified"] is True


class TestResendVerification:
    def test_requires_token(self):
        assert requests.post(f"{API}/auth/resend-verification", timeout=30).status_code == 401

    def test_unverified_account_is_accepted(self, db):
        _, token, user_id, _ = _signup("resend")
        r = requests.post(f"{API}/auth/resend-verification", headers=_auth(token), timeout=60)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["status"] in ("sent", "unavailable"), body

        if body["sent"] is True:
            assert body["status"] == "sent"
            rows = list(db.email_verifications.find({"user_id": user_id}))
            assert len(rows) == 1, rows
            assert "token_hash" in rows[0] and rows[0]["expires_at"] is not None
            db.email_verifications.delete_many({"user_id": user_id})
        else:
            # No mail provider: nothing is written, and the app is told so
            # rather than being left to wait for an email that never comes.
            assert body["status"] == "unavailable"
            assert db.email_verifications.count_documents({"user_id": user_id}) == 0

    def test_already_verified_short_circuits(self, db):
        _, token, user_id, _ = _signup("resendverified")
        _set_verified(db, user_id, True)
        db.email_verifications.delete_many({"user_id": user_id})

        r = requests.post(f"{API}/auth/resend-verification", headers=_auth(token), timeout=30)
        assert r.status_code == 200, r.text
        assert r.json() == {"status": "already_verified", "sent": False}
        # No point issuing a link for an address already confirmed.
        assert db.email_verifications.count_documents({"user_id": user_id}) == 0

    def test_only_one_token_stays_live(self, db):
        """Issuing a new link invalidates the previous one, so a stolen old email
        cannot still be used."""
        _, token, user_id, _ = _signup("resendtwice")
        first = requests.post(f"{API}/auth/resend-verification", headers=_auth(token), timeout=60).json()
        if first.get("sent") is not True:
            pytest.skip("email sending is not configured on this server")

        before = db.email_verifications.find_one({"user_id": user_id})
        assert before is not None
        requests.post(f"{API}/auth/resend-verification", headers=_auth(token), timeout=60)
        rows = list(db.email_verifications.find({"user_id": user_id}))
        assert len(rows) == 1, rows
        assert rows[0]["token_hash"] != before["token_hash"]
        db.email_verifications.delete_many({"user_id": user_id})


class TestVerifyEmailLink:
    """GET /auth/verify-email is opened in a browser, so every outcome is a
    readable HTML page -- but the status code still distinguishes them:
    _verify_result_page answers 200 when it confirmed and 400 when it refused."""

    def test_missing_token(self):
        r = requests.get(f"{API}/auth/verify-email", timeout=30)
        assert r.status_code == 400, r.status_code
        assert "text/html" in r.headers["content-type"]
        assert "not valid" in r.text.lower()

    def test_unknown_token_changes_nothing(self, db):
        _, _, user_id, _ = _signup("badtoken")
        r = requests.get(f"{API}/auth/verify-email", params={"token": "nope-" + "x" * 40}, timeout=30)
        assert r.status_code == 400, r.status_code
        assert "not valid" in r.text.lower()
        assert _is_verified(db, user_id) is False

    def test_good_token_confirms_and_is_consumed(self, db):
        _, _, user_id, _ = _signup("goodtoken")
        token = "tok-good-" + str(int(time.time() * 1000))
        _put_token(db, user_id, token)

        r = requests.get(f"{API}/auth/verify-email", params={"token": token}, timeout=30)
        assert r.status_code == 200, r.text  # 200 only on success; refusals are 400
        assert "confirmed" in r.text.lower(), r.text[:400]
        assert _is_verified(db, user_id) is True
        # Single use: the row is gone, so the same link cannot be replayed.
        assert db.email_verifications.count_documents({"user_id": user_id}) == 0

    def test_token_cannot_be_replayed(self, db):
        _, _, user_id, _ = _signup("replay")
        token = "tok-replay-" + str(int(time.time() * 1000))
        _put_token(db, user_id, token)

        assert "confirmed" in requests.get(
            f"{API}/auth/verify-email", params={"token": token}, timeout=30
        ).text.lower()
        again = requests.get(f"{API}/auth/verify-email", params={"token": token}, timeout=30)
        assert again.status_code == 400, again.status_code
        assert "not valid" in again.text.lower()

    def test_expired_token_is_refused(self, db):
        _, _, user_id, _ = _signup("expired")
        token = "tok-expired-" + str(int(time.time() * 1000))
        _put_token(db, user_id, token, hours=-1)

        r = requests.get(f"{API}/auth/verify-email", params={"token": token}, timeout=30)
        assert r.status_code == 400, r.status_code
        assert "expired" in r.text.lower(), r.text[:400]
        assert _is_verified(db, user_id) is False
        # The dead token is cleared out rather than left to be retried.
        assert db.email_verifications.count_documents({"user_id": user_id}) == 0


@pytest.mark.skipif(
    not VERIFICATION_ENFORCED,
    reason="REQUIRE_EMAIL_VERIFICATION is off, so /api/analyze does not gate on it",
)
class TestAnalyzeGate:
    def test_unverified_is_refused_with_a_machine_readable_code(self, db):
        """Only the refusal is tested: it returns before any Gemini call, so this
        costs nothing. Letting a verified account through would spend a real
        analysis on every run, which is why that case is left to manual testing.
        """
        _, token, user_id, _ = _signup("gate")
        assert _is_verified(db, user_id) is False

        r = requests.post(
            f"{API}/analyze",
            json={"images": [{"mimeType": "image/jpeg", "data": _jpeg_b64()}]},
            headers=_auth(token),
            timeout=60,
        )
        assert r.status_code == 403, r.text
        # The app branches on this header, because 403 is also "App is not activated".
        assert r.headers.get("X-Error-Code") == "email_not_verified", dict(r.headers)
        assert "confirm your email" in r.json().get("detail", "").lower()

    def test_nothing_was_charged_for_the_refusal(self, db):
        _, token, user_id, _ = _signup("gatecharge")
        requests.post(
            f"{API}/analyze",
            json={"images": [{"mimeType": "image/jpeg", "data": _jpeg_b64()}]},
            headers=_auth(token),
            timeout=60,
        )
        # Refused before payment: no successful analysis, no credit taken.
        usage = requests.get(f"{API}/billing/usage", headers=_auth(token), timeout=30).json()
        assert usage["analyses_used"] == 0, usage
        assert usage["credit_balance"] == 0, usage
