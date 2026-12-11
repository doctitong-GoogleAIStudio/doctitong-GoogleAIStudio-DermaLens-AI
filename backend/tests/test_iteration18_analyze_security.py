"""Iteration 18: Security-fixed /api/analyze endpoint tests.

Covers:
- Auth: no header -> 401, X-Activation-Key ignored -> 401, valid JWT -> 200.
- Validation (422): unsupported mime, data: prefix, 5 images, 0 images, non-base64, >8MB decoded.
- Google error text NOT leaked (mapped messages).
- analysis_logs row written for each call.
- /api/auth/signup, /login, /me still work (including 409 duplicate email).
"""
import base64
import io
import os
import uuid
from pathlib import Path

import pytest
import requests
from PIL import Image
from motor.motor_asyncio import AsyncIOMotorClient
from dotenv import load_dotenv

from conftest import mark_email_verified, requires_gemini

BACKEND_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND_DIR / ".env")

# conftest loads frontend/.env and backend/.env before any suite is imported.
# The old fallback here opened "/app/frontend/.env" by absolute path, which only
# ever existed in the original container.
BASE_URL = os.environ.get("EXPO_PUBLIC_BACKEND_URL", "http://localhost:8000").rstrip("/")

MONGO_URL = os.environ["MONGO_URL"]
DB_NAME = os.environ["DB_NAME"]

TEST_PASSWORD = "secret123"
TEST_NAME = "Iter18 Tester"


# ---------- helpers ----------
def _jpeg_bytes(size=(400, 400), color=(180, 100, 90), quality=85) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def _jpeg_b64(**kw) -> str:
    return base64.b64encode(_jpeg_bytes(**kw)).decode()


def _oversize_jpeg_b64() -> str:
    """Produce raw bytes whose base64-decoded length exceeds 8 MiB.

    The backend validator only checks decoded length, so any 8+ MB byte
    string encoded as base64 will trip the size rule.
    """
    data = os.urandom(8 * 1024 * 1024 + 1024)  # 8 MiB + 1 KiB
    return base64.b64encode(data).decode()


# ---------- fixtures ----------
@pytest.fixture(scope="module")
def account():
    """A freshly created account, with the address minted per setup.

    The address used to be a module-level constant. Under `--dist loadscope` a
    worker can be handed two class groups out of this module, which runs the
    module-scoped setup a second time in the same process -- and with a constant
    address the second signup collided with the first, so the fixture errored
    (409 today; a 500 before the signup race in server.py was fixed). Minting
    the address here makes a repeat setup harmless.

    Every test that needs the account now asks for this fixture. Three of them
    used to rely on the signup having happened without requesting anything,
    which only held because they sat in the same class as a test that did.
    """
    email = f"iter18-{uuid.uuid4().hex[:12]}@example.com"
    r = requests.post(
        f"{BASE_URL}/api/auth/signup",
        json={"full_name": TEST_NAME, "email": email, "password": TEST_PASSWORD},
        timeout=30,
    )
    assert r.status_code == 201, r.text
    return {"email": email, "response": r, "body": r.json()}


@pytest.fixture(scope="module")
def token(account):
    return account["body"]["access_token"]


@pytest.fixture(scope="module")
def auth_headers(token):
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


# ---------- Auth regression ----------
class TestAuth:
    def test_signup_returns_token_and_user(self, account):
        body = account["body"]
        assert account["response"].status_code == 201
        assert "access_token" in body and body["access_token"]
        assert body["token_type"] == "bearer"
        assert body["user"]["email"] == account["email"]
        assert body["user"]["full_name"] == TEST_NAME
        assert "id" in body["user"]

    def test_signup_duplicate_returns_409(self, account):
        r = requests.post(
            f"{BASE_URL}/api/auth/signup",
            json={"full_name": TEST_NAME, "email": account["email"], "password": TEST_PASSWORD},
            timeout=30,
        )
        assert r.status_code == 409, r.text

    def test_login_success(self, account):
        r = requests.post(
            f"{BASE_URL}/api/auth/login",
            json={"email": account["email"], "password": TEST_PASSWORD}, timeout=30,
        )
        assert r.status_code == 200, r.text
        assert "access_token" in r.json()

    def test_login_wrong_password(self, account):
        r = requests.post(
            f"{BASE_URL}/api/auth/login",
            json={"email": account["email"], "password": "wrongpass"}, timeout=30,
        )
        assert r.status_code == 401

    def test_me_returns_user(self, account, auth_headers):
        r = requests.get(f"{BASE_URL}/api/auth/me", headers=auth_headers, timeout=30)
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["email"] == account["email"]


# ---------- /api/analyze auth ----------
class TestAnalyzeAuth:
    def test_no_authorization_header_returns_401(self):
        r = requests.post(
            f"{BASE_URL}/api/analyze",
            json={"images": [{"mimeType": "image/jpeg", "data": _jpeg_b64()}]},
            timeout=30,
        )
        assert r.status_code == 401, r.text

    def test_activation_key_header_no_longer_authenticates(self):
        """X-Activation-Key must not be a way into /api/analyze.

        It used to be: a valid offline activation key authenticated the caller
        with no account at all, and this test asserted the 403 an *invalid* one
        got. Both the header and the HMAC secret behind it are gone, so the
        request is now simply unauthenticated. 401 is the pass condition --
        a 403 would mean the header is still being consulted, and a 200 would
        mean it still works.
        """
        r = requests.post(
            f"{BASE_URL}/api/analyze",
            headers={"X-Activation-Key": "AAAA-BBBB-CCCC-DDDD"},
            json={"images": [{"mimeType": "image/jpeg", "data": _jpeg_b64()}]},
            timeout=30,
        )
        assert r.status_code == 401, r.text

    @pytest.mark.parametrize("method,path", [
        ("post", "/api/device/request-activation"),
        ("post", "/api/device/activate"),
        ("get", "/api/device/status"),
        ("get", "/api/activation-tool"),
    ])
    def test_activation_routes_are_gone(self, method, path):
        """The offline-activation endpoints were removed; they must not come back.

        /activation-tool served the admin key generator with the HMAC secret
        embedded in the page, so its return would re-expose the secret to anyone
        who could reach the URL.
        """
        r = getattr(requests, method)(f"{BASE_URL}{path}", timeout=30)
        assert r.status_code == 404, f"{path} answered {r.status_code}: {r.text[:200]}"


# ---------- /api/analyze validation (422) ----------
class TestAnalyzeValidation:
    def test_unsupported_mime_gif(self, auth_headers):
        r = requests.post(
            f"{BASE_URL}/api/analyze",
            headers=auth_headers,
            json={"images": [{"mimeType": "image/gif", "data": _jpeg_b64()}]},
            timeout=30,
        )
        assert r.status_code == 422, r.text

    def test_data_prefix_rejected(self, auth_headers):
        r = requests.post(
            f"{BASE_URL}/api/analyze",
            headers=auth_headers,
            json={"images": [{"mimeType": "image/jpeg",
                              "data": "data:image/jpeg;base64,/9j/4AAQSkZ"}]},
            timeout=30,
        )
        assert r.status_code == 422, r.text

    def test_five_images_rejected(self, auth_headers):
        payload = {"images": [{"mimeType": "image/jpeg", "data": _jpeg_b64()} for _ in range(5)]}
        r = requests.post(f"{BASE_URL}/api/analyze", headers=auth_headers,
                          json=payload, timeout=30)
        assert r.status_code == 422, r.text

    def test_zero_images_rejected(self, auth_headers):
        r = requests.post(f"{BASE_URL}/api/analyze", headers=auth_headers,
                          json={"images": []}, timeout=30)
        assert r.status_code == 422, r.text

    def test_non_base64_rejected(self, auth_headers):
        r = requests.post(
            f"{BASE_URL}/api/analyze", headers=auth_headers,
            json={"images": [{"mimeType": "image/jpeg", "data": "!!!not-base64@@@"}]},
            timeout=30,
        )
        assert r.status_code == 422, r.text

    def test_over_8mb_rejected(self, auth_headers):
        big = _oversize_jpeg_b64()
        # Decoded length must exceed 8 MiB
        assert len(base64.b64decode(big)) > 8 * 1024 * 1024
        r = requests.post(
            f"{BASE_URL}/api/analyze", headers=auth_headers,
            json={"images": [{"mimeType": "image/jpeg", "data": big}]},
            timeout=60,
        )
        assert r.status_code == 422, r.text[:300]


# ---------- /api/analyze success + logging ----------
@requires_gemini
class TestAnalyzeSuccess:
    """Runs ONE real Gemini analysis (cost-aware) and checks response + logging.

    Skipped unless the backend holds a GEMINI_API_KEY: without one /api/analyze
    answers 500, so there is nothing here that could pass.
    """

    REQUIRED_KEYS = {"imageQuality", "assessmentPossible", "moreInfoNeeded",
                     "mostLikelyDiagnosis", "differentialDiagnoses", "redFlags",
                     "nextSteps", "disclaimer"}

    @pytest.mark.asyncio
    async def _count_logs_after(self, since_ts):
        c = AsyncIOMotorClient(MONGO_URL)
        try:
            db = c[DB_NAME]
            cnt = await db.analysis_logs.count_documents(
                {"created_at": {"$gte": since_ts}}
            )
            latest = await db.analysis_logs.find(
                {"created_at": {"$gte": since_ts}}
            ).sort("created_at", -1).to_list(1)
            return cnt, latest
        finally:
            c.close()

    def test_valid_jwt_returns_200_with_all_keys_and_logs(self, account, auth_headers):
        from datetime import datetime, timezone

        # This suite predates email verification: it signs up a fresh account,
        # which is unconfirmed, and with REQUIRE_EMAIL_VERIFICATION on the gate
        # answers 403 (X-Error-Code: email_not_verified) before any analysis
        # runs. Confirm the address first -- the gate itself is covered by
        # test_iteration23_email_verification.py, not here.
        mark_email_verified(account["email"])

        started = datetime.now(timezone.utc)

        r = requests.post(
            f"{BASE_URL}/api/analyze", headers=auth_headers,
            json={"images": [{"mimeType": "image/jpeg", "data": _jpeg_b64()}]},
            timeout=180,
        )
        assert r.status_code == 200, r.text[:500]
        body = r.json()
        missing = self.REQUIRED_KEYS - set(body.keys())
        assert not missing, f"Response missing keys: {missing}. Got: {sorted(body.keys())}"

        # Google-error text should never appear
        blob = str(body).lower()
        for leak in ("aiza", "generativelanguage", "x-goog-api-key",
                     "google api", "project"):
            # 'project' can appear legitimately in medical text, so only alarm on obvious leaks
            if leak in ("aiza", "generativelanguage", "x-goog-api-key"):
                assert leak not in blob, f"Google-related string leaked: {leak}"

        # Check analysis_logs entry synchronously via a small helper
        import asyncio
        cnt, latest = asyncio.get_event_loop().run_until_complete(
            self._count_logs_after(started)
        )
        assert cnt >= 1, "No analysis_logs row was written"
        row = latest[0]
        for field in ("principal_kind", "image_count", "latency_ms", "status", "model"):
            assert field in row, f"analysis_logs row missing {field}: {row}"
        assert row["status"] == 200
        assert row["image_count"] == 1
        assert row["principal_kind"] == "user"
        assert row.get("user_id"), "user_id should be set for JWT principal"
