import os
import re
import sys
import io
import time
import base64
import binascii
import hashlib
import json
import logging
from pathlib import Path
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import jwt
import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, APIRouter, Depends, Header, HTTPException, status
from fastapi.responses import HTMLResponse, Response
from starlette.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool
from fastapi.security import OAuth2PasswordBearer
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, EmailStr, Field, field_validator
from passlib.context import CryptContext
from bson import ObjectId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')
# Sibling module with the public HTML pages, importable however uvicorn is launched.
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
from pages import render_account_deletion_page, render_privacy_policy_page  # noqa: E402
from mailer import send_email, email_enabled, admin_recipients, describe_config  # noqa: E402

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

JWT_SECRET = os.environ['JWT_SECRET']
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "43200"))


# Gemini is called ONLY from here. The key must never reach the mobile bundle.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.1-pro-preview")
GEMINI_ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
GEMINI_TIMEOUT_SECONDS = 90.0
# A stolen token must not be able to drain the AI budget.
ANALYSES_PER_HOUR = int(os.getenv("ANALYSES_PER_HOUR", "10"))
# Free analyses per ACCOUNT before the paywall. Counted from analysis_logs so a reinstall
# cannot reset it. Must match FREE_ANALYSES in frontend/src/billing/products.ts.
# NOTE: this is reported by /api/billing/usage and enforced by the app, not here.
FREE_ANALYSES = int(os.getenv("FREE_ANALYSES", "1"))
# Hard ceiling on analyses per account per calendar month (UTC). Unlike FREE_ANALYSES
# this IS enforced server-side, so a modified client cannot spend past it.
#
# The default is deliberately low. Until ENFORCE_PAYWALL is on, this cap applies
# to every account equally, subscribed or not, and signups are unlimited — so the
# exposure is this figure multiplied by however many accounts someone cares to
# create, not by your subscriber count. At ~$0.013 per analysis (measured with
# scripts/measure-gemini-cost.py) 30/month is ~$0.39 per account, and still a scan
# a day, which is far more than a real patient needs.
#
# Analyses paid for with a credit are exempt (see analyze): this bounds free and
# unpaid usage, not usage someone has already paid for.
# Set to 0 for no monthly ceiling.
ANALYSES_PER_MONTH = int(os.getenv("ANALYSES_PER_MONTH", "30"))
# Enforce the paywall server-side: the free allowance first, then credits.
# Off by default and deliberately so: credits are only granted once the app
# reports a purchase token to /api/billing/credits/purchase, so enabling this
# before that path works end to end would refuse customers who have paid. Watch
# the "paywall: would block" lines in the log first, then enable.
ENFORCE_PAYWALL = os.getenv("ENFORCE_PAYWALL", "false").strip().lower() in ("1", "true", "yes")

# Google Play consumable products that grant analysis credits, as
# "productId:credits" pairs. These ids must exist in Play Console as MANAGED
# (consumable) products, and the credit counts must match what the store listing
# promises — this mapping is what actually gets granted.
def _parse_credit_products(raw: str) -> dict:
    out = {}
    for pair in raw.split(","):
        pair = pair.strip()
        if not pair:
            continue
        pid, _, n = pair.partition(":")
        try:
            credits = int(n)
        except ValueError:
            # logging is not configured this early; fail loudly instead of
            # silently granting the wrong number of credits.
            raise RuntimeError(f"CREDIT_PRODUCTS: malformed entry {pair!r}")
        if pid.strip() and credits > 0:
            out[pid.strip()] = credits
    return out


CREDIT_PRODUCTS = _parse_credit_products(
    os.getenv("CREDIT_PRODUCTS", "credits_10:10,credits_30:30,credits_100:100")
)

# Outbound email (admin notifications only) is handled by mailer.py: SMTP or the
# Resend API, whichever is configured. Leave it unconfigured to disable email —
# every endpoint still works, it just reports emailed: false.
# Recipients (ADMIN_EMAIL) and provider credentials are read by mailer.py.
EMAIL_FROM_NAME = os.environ.get("EMAIL_FROM_NAME", "DermaLens AI")

# Comma-separated web origins allowed to call this API from a browser, e.g.
# "https://app.aivicventures.com". Defaults to "*" (any origin).
CORS_ALLOW_ORIGINS = [o.strip() for o in os.environ.get("CORS_ALLOW_ORIGINS", "*").split(",") if o.strip()] or ["*"]
# Public pages (privacy policy / account deletion) and Google Play server-side verification.
SUPPORT_EMAIL = os.environ.get("SUPPORT_EMAIL", "")
# Absolute https origin of this backend as seen from the internet, e.g. https://api.example.com.
# Only used to print the account-deletion URL inside the privacy policy text.
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
# Must equal android.package in frontend/app.json. Play binds this permanently on the
# first upload, so it cannot change once the app is published.
ANDROID_PACKAGE_NAME = os.environ.get("ANDROID_PACKAGE_NAME", "com.aivicventures.dermalensai.app")
# Google Cloud service-account JSON (inline or file path) with the Play Console "View financial data /
# Manage orders and subscriptions" permission. Required to sell credits: without it
# POST /billing/credits/purchase answers 503. The rest of the server runs fine without it.
PLAY_SERVICE_ACCOUNT_JSON = os.environ.get("PLAY_SERVICE_ACCOUNT_JSON", "")
# How long the sha256(email)+date deletion record is kept (legal / fraud / billing disputes).
DELETION_RECORD_RETENTION_DAYS = int(os.getenv("DELETION_RECORD_RETENTION_DAYS", "730"))

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login", auto_error=True)

logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

app = FastAPI()
api_router = APIRouter(prefix="/api")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class SignupIn(BaseModel):
    full_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class PublicUser(BaseModel):
    id: str
    full_name: str
    email: EmailStr
    # The app needs this to know whether to show its "confirm your email"
    # prompt. Accounts predating verification have no such field, so True
    # grandfathers them in -- the same default every other read of the flag
    # uses (see /auth/resend-verification and the analyze gate).
    email_verified: bool = True


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: PublicUser


class ClinicalHistoryIn(BaseModel):
    location: Optional[str] = None
    duration: Optional[str] = None
    symptoms: Optional[str] = None
    evolution: Optional[str] = None
    medicalHistory: Optional[str] = None
    notes: Optional[str] = None


ALLOWED_IMAGE_MIMES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}
MAX_IMAGE_BYTES = 8 * 1024 * 1024


class AnalyzeImageIn(BaseModel):
    mimeType: str
    data: str  # raw base64, no "data:" prefix

    @field_validator("mimeType")
    @classmethod
    def _check_mime(cls, v: str) -> str:
        mime = v.strip().lower()
        if mime not in ALLOWED_IMAGE_MIMES:
            raise ValueError(f"Unsupported image type '{v}'. Allowed: {', '.join(sorted(ALLOWED_IMAGE_MIMES))}.")
        return mime

    @field_validator("data")
    @classmethod
    def _check_data(cls, v: str) -> str:
        payload = v.strip()
        if not payload:
            raise ValueError("Image data is empty.")
        if payload.startswith("data:"):
            raise ValueError("Send raw base64 without the 'data:' prefix.")
        try:
            decoded = base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("Image data is not valid base64.")
        if not decoded:
            raise ValueError("Image data is empty.")
        if len(decoded) > MAX_IMAGE_BYTES:
            raise ValueError("Each image must be 8 MB or smaller.")
        return payload


class AnalyzeIn(BaseModel):
    images: List[AnalyzeImageIn] = Field(min_length=1, max_length=4)
    history: Optional[ClinicalHistoryIn] = None
    viewLabels: Optional[List[str]] = None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def normalized_email(email: str) -> str:
    return email.strip().lower()


def create_access_token(user_id: str) -> str:
    now = datetime.now(timezone.utc)
    claims = {"sub": user_id, "iat": now, "exp": now + timedelta(minutes=JWT_EXPIRE_MINUTES)}
    return jwt.encode(claims, JWT_SECRET, algorithm=JWT_ALGORITHM)


def public_user(doc: dict) -> PublicUser:
    return PublicUser(
        id=str(doc["_id"]),
        full_name=doc["full_name"],
        email=doc["email"],
        email_verified=bool(doc.get("email_verified", True)),
    )


async def get_current_user(token: str = Depends(oauth2_scheme)) -> PublicUser:
    cred_exc = HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,
                             detail="Invalid or expired token",
                             headers={"WWW-Authenticate": "Bearer"})
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        user_id = payload.get("sub")
        if not user_id or not ObjectId.is_valid(user_id):
            raise cred_exc
    except jwt.PyJWTError:
        raise cred_exc
    doc = await db.users.find_one({"_id": ObjectId(user_id)})
    if not doc:
        raise cred_exc
    return public_user(doc)


# Reject addresses whose domain cannot receive mail (gmail.con, made-up domains).
# This is a typo-catcher, not proof of ownership — that is REQUIRE_EMAIL_VERIFICATION.
VERIFY_EMAIL_DELIVERABILITY = os.getenv("VERIFY_EMAIL_DELIVERABILITY", "true").strip().lower() in ("1", "true", "yes")
DNS_TIMEOUT_SECONDS = float(os.getenv("DNS_TIMEOUT_SECONDS", "4"))
# Known-good domain used only to tell "this domain is fake" apart from "our DNS
# is broken". If this fails to resolve, no negative answer can be trusted.
DNS_CONTROL_DOMAIN = os.getenv("DNS_CONTROL_DOMAIN", "google.com")


# Proof that the person owns the address. Requires a working mail provider, so
# it stays off until one is configured — see ENFORCE_PAYWALL for the same pattern.
REQUIRE_EMAIL_VERIFICATION = os.getenv("REQUIRE_EMAIL_VERIFICATION", "false").strip().lower() in ("1", "true", "yes")
EMAIL_VERIFICATION_TTL_HOURS = int(os.getenv("EMAIL_VERIFICATION_TTL_HOURS", "48"))


def _dns_lookup(resolver, name: str, rtype: str) -> Optional[bool]:
    """True = records exist, False = authoritatively none, None = could not tell."""
    import dns.resolver as _r
    try:
        resolver.resolve(name, rtype)
        return True
    except (_r.NoAnswer, _r.NXDOMAIN):
        return False
    except Exception:
        # Timeout, SERVFAIL, no nameservers reachable — not an answer.
        return None


def _domain_accepts_mail_sync(domain: str) -> Optional[bool]:
    """True / False / None(unknown). Blocking: callers use a thread."""
    import dns.resolver as _r
    resolver = _r.Resolver()
    resolver.timeout = DNS_TIMEOUT_SECONDS
    resolver.lifetime = DNS_TIMEOUT_SECONDS

    mx = _dns_lookup(resolver, domain, "MX")
    if mx is True:
        return True
    if mx is None:
        return None
    # No MX is not fatal: a domain with an A/AAAA record has an implicit MX.
    for rtype in ("A", "AAAA"):
        got = _dns_lookup(resolver, domain, rtype)
        if got is True:
            return True
        if got is None:
            return None
    # Everything said "no". Only believe it if DNS itself is healthy, otherwise
    # a resolver outage would reject every signup including valid ones.
    if _dns_lookup(resolver, DNS_CONTROL_DOMAIN, "A") is not True:
        return None
    return False


async def email_domain_is_deliverable(email: str) -> Optional[bool]:
    if not VERIFY_EMAIL_DELIVERABILITY:
        return None
    domain = email.rpartition("@")[2].strip().lower()
    if not domain:
        return False
    try:
        return await run_in_threadpool(_domain_accepts_mail_sync, domain)
    except Exception as e:
        logger.error(f"deliverability check failed for {domain}: {e}")
        return None


def _hash_token(token: str) -> str:
    """Verification tokens are stored hashed: a database copy must not be usable
    to verify someone else's address."""
    return hashlib.sha256(token.encode()).hexdigest()


async def issue_email_verification(user_id: str, email: str, full_name: str) -> bool:
    """Creates a single-use verification link and emails it. False when email is
    not configured or sending failed — the caller decides how much that matters."""
    import secrets
    if not PUBLIC_BASE_URL:
        logger.error("PUBLIC_BASE_URL is not set; cannot build a verification link")
        return False
    if not email_enabled():
        return False

    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(hours=EMAIL_VERIFICATION_TTL_HOURS)
    try:
        # One live token per account: issuing a new one invalidates the old.
        await db.email_verifications.delete_many({"user_id": user_id})
        await db.email_verifications.insert_one({
            "user_id": user_id,
            "token_hash": _hash_token(token),
            "expires_at": expires,
            "created_at": datetime.now(timezone.utc),
        })
    except Exception as e:
        logger.error(f"could not store verification token for {user_id}: {e}")
        return False

    link = f"{PUBLIC_BASE_URL}/api/auth/verify-email?token={token}"
    from html import escape
    html = (
        '<table role="presentation" width="100%" style="font-family:Arial,sans-serif;color:#111814">'
        '<tr><td style="padding:24px">'
        f'<h2 style="margin:0 0 8px">Confirm your email</h2>'
        f'<p style="margin:0 0 16px;color:#5C7066">Hello {escape(full_name)}, please confirm this '
        f'address to finish setting up your {escape(EMAIL_FROM_NAME)} account.</p>'
        f'<p style="margin:0 0 24px"><a href="{escape(link)}" '
        'style="background:#5C947A;color:#0A140F;text-decoration:none;padding:13px 22px;'
        'border-radius:10px;font-weight:700;display:inline-block">Confirm my email</a></p>'
        f'<p style="margin:0 0 8px;font-size:13px;color:#5C7066">Or paste this into your browser:<br/>'
        f'<span style="font-family:monospace;font-size:12px">{escape(link)}</span></p>'
        f'<p style="font-size:12px;color:#8E9E96;margin-top:24px">This link expires in '
        f'{EMAIL_VERIFICATION_TTL_HOURS} hours. If you did not create this account, ignore this email.</p>'
        '</td></tr></table>'
    )
    return await send_email([email], f"Confirm your {EMAIL_FROM_NAME} email", html)


def _verify_result_page(title: str, message: str, ok: bool) -> HTMLResponse:
    colour = "#5C947A" if ok else "#E05A6B"
    from html import escape
    return HTMLResponse(
        status_code=200 if ok else 400,
        content=(
            '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"/>'
            '<meta name="viewport" content="width=device-width,initial-scale=1"/>'
            f'<title>{escape(title)}</title></head>'
            '<body style="margin:0;background:#101412;color:#E6EFEB;font-family:-apple-system,'
            'Segoe UI,Roboto,Arial,sans-serif;display:flex;align-items:center;'
            'justify-content:center;min-height:100vh;padding:24px">'
            '<div style="background:#181D1A;border:1px solid #2B3831;border-radius:20px;'
            'max-width:420px;width:100%;padding:32px;text-align:center">'
            f'<h1 style="font-size:20px;margin:0 0 10px;color:{colour}">{escape(title)}</h1>'
            f'<p style="color:#8E9E96;margin:0;font-size:15px;line-height:1.5">{escape(message)}</p>'
            '</div></body></html>'
        ),
    )


async def hash_password(password: str) -> str:
    """bcrypt is CPU-bound and takes ~300ms at 12 rounds. Called directly from an
    async endpoint it blocks that worker entirely — every other request on it,
    including /api/health, waits. Run it on a thread."""
    return await run_in_threadpool(pwd_context.hash, password)


async def verify_password(password: str, password_hash: str) -> bool:
    """See hash_password: same cost, same reason."""
    return await run_in_threadpool(pwd_context.verify, password, password_hash)


def month_window(now: Optional[datetime] = None) -> tuple:
    """First instant of the current UTC calendar month, and of the next one.

    ANALYSES_PER_MONTH bounds usage nobody has paid for, so there is no purchase
    whose anniversary could define the period: credit packs are one-off, and
    analyses paid for with a credit are exempt from the cap. Everyone therefore
    shares the same calendar month, reported to the app as `monthly_resets_at`.
    """
    now = now or datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    # Day 32 of any month always lands in the next one; snap back to its 1st.
    nxt = (start + timedelta(days=32)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start, nxt


class Principal(BaseModel):
    """Who is calling /api/analyze.

    Only signed-in accounts remain. Offline device activation used to be a
    second kind here, reached with an X-Activation-Key header and no account at
    all; it was removed along with its HMAC secret. `kind` is kept because
    analysis_logs rows written while that existed carry it.
    """
    kind: str  # "user"
    id: str


async def analyze_principal(
    authorization: Optional[str] = Header(default=None),
) -> Principal:
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization.split(" ", 1)[1].strip()
        user = await get_current_user(token)
        return Principal(kind="user", id=user.id)

    raise HTTPException(status_code=401, detail="Not authenticated",
                        headers={"WWW-Authenticate": "Bearer"})


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------
DUPLICATE_EMAIL_DETAIL = "An account with this email already exists."


@api_router.post("/auth/signup", response_model=TokenOut, status_code=201)
async def signup(data: SignupIn):
    email = normalized_email(str(data.email))
    # Cheap pre-check so the usual case answers 409 without hashing a password
    # or waiting on DNS. It is not the guard -- see the insert below.
    existing = await db.users.find_one({"email": email})
    if existing:
        raise HTTPException(status_code=409, detail=DUPLICATE_EMAIL_DETAIL)

    # None means we could not determine it (DNS trouble); let the signup through
    # rather than turning a resolver outage into a total signup outage.
    if await email_domain_is_deliverable(email) is False:
        raise HTTPException(
            status_code=400,
            detail="That email address does not look deliverable. Please check it for typos.",
        )
    user = {
        "full_name": data.full_name.strip(),
        "email": email,
        "password_hash": await hash_password(data.password),
        "created_at": datetime.now(timezone.utc),
        # Written explicitly so accounts predating this feature (which have no
        # such field) are grandfathered in rather than locked out.
        "email_verified": False,
    }
    # The unique index on users.email is the real guard. Everything between the
    # pre-check above and this insert awaits -- a DNS lookup and a deliberately
    # slow password hash -- so two signups racing for one address both get past
    # the pre-check, and the loser's insert violates the index. Unhandled, that
    # surfaced as a 500: double-tapping "Sign up" was enough to produce one.
    try:
        result = await db.users.insert_one(user)
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail=DUPLICATE_EMAIL_DETAIL)
    user["_id"] = result.inserted_id
    pu = public_user(user)
    # Best effort: a mail failure must not cost the user their account. They can
    # sign in and ask for another link.
    await issue_email_verification(pu.id, email, user["full_name"])
    return TokenOut(access_token=create_access_token(pu.id), user=pu)


@api_router.post("/auth/login", response_model=TokenOut)
async def login(data: LoginIn):
    email = normalized_email(str(data.email))
    user = await db.users.find_one({"email": email})
    if not user or not await verify_password(data.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.",
                            headers={"WWW-Authenticate": "Bearer"})
    pu = public_user(user)
    return TokenOut(access_token=create_access_token(pu.id), user=pu)


@api_router.get("/auth/me", response_model=PublicUser)
async def me(current_user: PublicUser = Depends(get_current_user)):
    return current_user


@api_router.get("/auth/email-exists")
async def email_exists(email: str):
    """Lets the app tell 'wrong password' apart from 'unknown account' on sign-in.
    Reveals nothing that /auth/signup's 409 does not already reveal."""
    doc = await db.users.find_one({"email": normalized_email(email)}, {"_id": 1})
    return {"exists": bool(doc)}


# ---------------------------------------------------------------------------
# AI Analysis
# ---------------------------------------------------------------------------
ANALYSIS_SYSTEM = (
    "You are an expert AI dermatologist assisting with preliminary, educational visual analysis "
    "of skin lesion photographs. You never claim certainty and always include a medical disclaimer.\n\n"
    "First, assess the quality of the provided image(s) for clinical analysis. Rate quality as "
    "'Excellent', 'Good', 'Fair', or 'Poor' based on lighting, focus/clarity and framing, with brief "
    "feedback. Then analyze the morphology of the lesion(s) (color, shape, border, size, texture) and "
    "identify key features based ONLY on the information supplied to you.\n\n"
    "If the supplied information is genuinely insufficient for a useful assessment (for example a "
    "severely blurred, dark or overexposed photograph, or a view too distant to show the lesion), do "
    "NOT invent a confident diagnosis: set \"assessmentPossible\" to false and list specific, "
    "actionable items in \"moreInfoNeeded\" (e.g. 'Take a closer, well-lit photo', 'Add another angle', "
    "'Tell us how long the lesion has been present'). Otherwise set \"assessmentPossible\" to true and "
    "leave \"moreInfoNeeded\" as an empty array.\n\n"
    "Respond with a SINGLE valid JSON object and NOTHING ELSE (no markdown, no code fences). "
    "Use exactly this shape:\n"
    "{\n"
    '  "imageQuality": { "score": "Excellent|Good|Fair|Poor", "feedback": "string" },\n'
    '  "assessmentPossible": true,\n'
    '  "moreInfoNeeded": [ "string" ],\n'
    '  "mostLikelyDiagnosis": { "conditionName": "string", "confidence": "High|Medium|Low", '
    '"description": "string", "urgency": "Routine|Requires Prompt Attention|Urgent", "urgencyReason": "string" },\n'
    '  "differentialDiagnoses": [ { "conditionName": "string", "confidence": "High|Medium|Low", "description": "string" } ],\n'
    '  "redFlags": [ "string" ],\n'
    '  "nextSteps": [ "string" ],\n'
    '  "disclaimer": "string"\n'
    "}\n"
    "When assessmentPossible is false, still fill mostLikelyDiagnosis with conditionName "
    "'Insufficient information', confidence 'Low' and a short explanation.\n"
    "The disclaimer must clearly state this is an AI-generated analysis and not a substitute for "
    "professional medical advice."
)

HISTORY_LABELS = {
    "location": "Anatomical location",
    "duration": "Duration",
    "symptoms": "Symptoms",
    "evolution": "Lesion evolution",
    "medicalHistory": "Relevant medical history",
    "notes": "Additional description",
}


def _build_analysis_prompt(data: "AnalyzeIn") -> str:
    parts: List[str] = []
    n = len(data.images)

    if n == 1:
        parts.append(
            "You are evaluating this case using a single clinical photograph. Carefully assess the "
            "visible findings, but recognize the limitations of a single image. Do not infer features "
            "that cannot be reliably seen. Generate a reasonable ranked differential diagnosis and "
            "communicate uncertainty appropriately."
        )
    else:
        parts.append(
            f"You are evaluating {n} photographs of the SAME lesion or eruption taken from different "
            "views, distances, or angles. Treat them as one clinical case. Integrate information across "
            "all images rather than diagnosing each photograph independently."
        )
        if data.viewLabels:
            labels = ", ".join(v for v in data.viewLabels if v)
            if labels:
                parts.append(f"The photographs are labelled by the user as: {labels}.")

    supplied = []
    if data.history:
        for field, label in HISTORY_LABELS.items():
            value = (getattr(data.history, field) or "").strip()
            if value:
                supplied.append(f"- {label}: {value}")

    if supplied:
        parts.append(
            "Integrate the supplied clinical history, symptoms, anatomical location, duration, "
            "evolution, medications, exposures, and other relevant information with the visual findings "
            "when generating the differential assessment.\n\nClinical history provided by the patient:\n"
            + "\n".join(supplied)
        )
    else:
        parts.append(
            "No clinical history was provided. Base your assessment on the image(s) alone and say so "
            "where relevant."
        )

    parts.append(
        "Return ONLY the JSON object described in your instructions."
    )
    return "\n\n".join(parts)


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text.strip())
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1:
        text = text[start:end + 1]
    return json.loads(text)


GEMINI_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "imageQuality": {
            "type": "object",
            "properties": {
                "score": {"type": "string", "enum": ["Excellent", "Good", "Fair", "Poor"]},
                "feedback": {"type": "string"},
            },
            "required": ["score", "feedback"],
        },
        "assessmentPossible": {"type": "boolean"},
        "moreInfoNeeded": {"type": "array", "items": {"type": "string"}},
        "mostLikelyDiagnosis": {
            "type": "object",
            "properties": {
                "conditionName": {"type": "string"},
                "confidence": {"type": "string", "enum": ["High", "Medium", "Low"]},
                "description": {"type": "string"},
                "urgency": {
                    "type": "string",
                    "enum": ["Routine", "Requires Prompt Attention", "Urgent"],
                },
                "urgencyReason": {"type": "string"},
            },
            "required": ["conditionName", "confidence", "description", "urgency", "urgencyReason"],
        },
        "differentialDiagnoses": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "conditionName": {"type": "string"},
                    "confidence": {"type": "string", "enum": ["High", "Medium", "Low"]},
                    "description": {"type": "string"},
                },
                "required": ["conditionName", "confidence", "description"],
            },
        },
        "redFlags": {"type": "array", "items": {"type": "string"}},
        "nextSteps": {"type": "array", "items": {"type": "string"}},
        "disclaimer": {"type": "string"},
    },
    "required": [
        "imageQuality",
        "assessmentPossible",
        "moreInfoNeeded",
        "mostLikelyDiagnosis",
        "differentialDiagnoses",
        "redFlags",
        "nextSteps",
        "disclaimer",
    ],
}


async def _log_analysis(principal: Principal, image_count: int, started: float,
                        status_code: int, refund_user_id: Optional[str] = None) -> None:
    # Every failure path in analyze() logs before raising, so this is the one
    # place that reliably sees them all. A reserved credit must come back.
    if refund_user_id and status_code != 200:
        await refund_credit(refund_user_id)
    try:
        await db.analysis_logs.insert_one({
            "principal_kind": principal.kind,
            "user_id": principal.id if principal.kind == "user" else None,
            # Always None now that device activation is gone. Kept so rows written
            # before its removal and rows written after share one shape.
            "activation_device_id": None,
            "image_count": image_count,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "status": status_code,
            "model": GEMINI_MODEL,
            "created_at": datetime.now(timezone.utc),
        })
    except Exception as e:  # logging must never break the request
        logger.error(f"analysis_logs write failed: {e}")


@api_router.get("/auth/verify-email", response_class=HTMLResponse)
async def verify_email(token: str = ""):
    """Target of the link in the confirmation email. Single use."""
    if not token.strip():
        return _verify_result_page("Link not valid", "This confirmation link is missing its token.", False)

    record = await db.email_verifications.find_one({"token_hash": _hash_token(token.strip())})
    if not record:
        return _verify_result_page(
            "Link not valid",
            "This link has already been used, or a newer one was sent. Request a new one from the app.",
            False,
        )

    expires = record.get("expires_at")
    if expires and expires.replace(tzinfo=expires.tzinfo or timezone.utc) <= datetime.now(timezone.utc):
        await db.email_verifications.delete_many({"user_id": record["user_id"]})
        return _verify_result_page("Link expired", "Request a new confirmation email from the app.", False)

    try:
        await db.users.update_one({"_id": ObjectId(record["user_id"])},
                                  {"$set": {"email_verified": True,
                                            "email_verified_at": datetime.now(timezone.utc)}})
    except Exception as e:
        logger.error(f"could not mark {record['user_id']} verified: {e}")
        return _verify_result_page("Something went wrong", "Please try the link again shortly.", False)

    await db.email_verifications.delete_many({"user_id": record["user_id"]})
    return _verify_result_page("Email confirmed", "You can go back to the app and carry on.", True)


@api_router.post("/auth/resend-verification")
async def resend_verification(current_user: PublicUser = Depends(get_current_user)):
    user = await db.users.find_one({"_id": ObjectId(current_user.id)})
    if not user:
        raise HTTPException(status_code=404, detail="Account not found.")
    if user.get("email_verified", True):
        return {"status": "already_verified", "sent": False}
    sent = await issue_email_verification(current_user.id, user["email"], user.get("full_name", ""))
    return {"status": "sent" if sent else "unavailable", "sent": sent}


# ---------------------------------------------------------------------------
# Analysis credits
#
# MongoDB here is a standalone node, so there are no multi-document
# transactions. The design works without them:
#   * credit_purchases has a unique index on purchase_token, so a replayed
#     purchase can never be granted twice.
#   * Granting is a two-step claim: atomically stamp credited_at on the purchase
#     (only succeeds once), then increment the balance. If the increment fails
#     after the claim the user is under-credited, which is logged loudly and can
#     be repaired by hand — the opposite order would over-credit on a retry, and
#     giving money away silently is the worse failure.
#   * Spending is a single atomic find_one_and_update guarded by balance >= 1,
#     so concurrent requests cannot drive the balance negative.
# ---------------------------------------------------------------------------
async def credit_balance(user_id: str) -> int:
    doc = await db.credit_balances.find_one({"user_id": user_id})
    return int((doc or {}).get("balance", 0))


async def grant_credits(user_id: str, product_id: str, purchase_token: str,
                        credits: int, order_id: Optional[str] = None) -> dict:
    """Idempotent. Returns {granted, credits, balance, reason}."""
    now = datetime.now(timezone.utc)
    try:
        await db.credit_purchases.insert_one({
            "purchase_token": purchase_token,
            "user_id": user_id,
            "product_id": product_id,
            "credits": credits,
            "order_id": order_id,
            "verified_at": now,
            "credited_at": None,
        })
    except DuplicateKeyError:
        pass  # seen before; the claim below decides whether it was ever credited

    claimed = await db.credit_purchases.find_one_and_update(
        {"purchase_token": purchase_token, "credited_at": None},
        {"$set": {"credited_at": now}},
        return_document=ReturnDocument.AFTER,
    )
    if not claimed:
        return {"granted": False, "credits": 0,
                "balance": await credit_balance(user_id), "reason": "already_credited"}

    try:
        await db.credit_balances.update_one(
            {"user_id": user_id},
            {"$inc": {"balance": credits}, "$set": {"updated_at": now}},
            upsert=True,
        )
    except Exception as e:
        # Claimed but not credited: the user is owed. Loud, and recoverable by
        # hand from credit_purchases.
        logger.error("CREDITS OWED user=%s token=%s credits=%d — increment failed: %s",
                     user_id, purchase_token, credits, e)
        raise HTTPException(status_code=500,
                            detail="Your purchase was received but could not be applied. Contact support.")

    return {"granted": True, "credits": credits,
            "balance": await credit_balance(user_id), "reason": "granted"}


async def spend_credit(user_id: str) -> bool:
    """Atomically takes one credit. False when the balance is empty."""
    doc = await db.credit_balances.find_one_and_update(
        {"user_id": user_id, "balance": {"$gte": 1}},
        {"$inc": {"balance": -1}, "$set": {"updated_at": datetime.now(timezone.utc)}},
        return_document=ReturnDocument.AFTER,
    )
    return doc is not None


async def refund_credit(user_id: str) -> None:
    """Returns a credit reserved for an analysis that then failed. Never raises:
    a refund failure must not replace the error the user actually hit."""
    try:
        await db.credit_balances.update_one(
            {"user_id": user_id},
            {"$inc": {"balance": 1}, "$set": {"updated_at": datetime.now(timezone.utc)}},
            upsert=True,
        )
    except Exception as e:
        logger.error("CREDIT REFUND FAILED user=%s: %s", user_id, e)


class CreditPurchaseIn(BaseModel):
    productId: str
    purchaseToken: str


@api_router.get("/billing/credits")
async def get_credits(current_user: PublicUser = Depends(get_current_user)):
    return {"balance": await credit_balance(current_user.id),
            "products": CREDIT_PRODUCTS}


@api_router.post("/billing/credits/purchase")
async def purchase_credits(data: CreditPurchaseIn,
                           current_user: PublicUser = Depends(get_current_user)):
    """Verifies a Google Play consumable purchase and grants its credits.

    The app must call this BEFORE consuming the purchase locally: once consumed,
    the token may no longer verify. Consume only after a successful response.
    """
    credits = CREDIT_PRODUCTS.get(data.productId)
    if not credits:
        raise HTTPException(status_code=400, detail="Unknown product.")
    if not PLAY_SERVICE_ACCOUNT_JSON.strip():
        raise HTTPException(status_code=503, detail="Purchases are not configured on this server.")

    try:
        token = await run_in_threadpool(_play_access_token_sync)
    except Exception as e:
        logger.error(f"Play service-account auth failed: {e}")
        raise HTTPException(status_code=500, detail="Purchase verification is misconfigured.")

    url = (
        f"https://androidpublisher.googleapis.com/androidpublisher/v3/applications/{ANDROID_PACKAGE_NAME}"
        f"/purchases/products/{data.productId}/tokens/{data.purchaseToken}"
    )
    try:
        async with httpx.AsyncClient(timeout=20) as hc:
            resp = await hc.get(url, headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as e:
        logger.error(f"Play API transport error: {e}")
        raise HTTPException(status_code=502, detail="Google Play could not be reached. Please try again.")

    if resp.status_code in (404, 410):
        raise HTTPException(status_code=400, detail="That purchase could not be found.")
    if resp.status_code != 200:
        logger.error(f"Play products.get HTTP {resp.status_code}: {resp.text[:300]}")
        raise HTTPException(status_code=502, detail="Google Play returned an error. Please try again.")

    payload = resp.json()
    # 0 = purchased, 1 = cancelled, 2 = pending.
    if payload.get("purchaseState") != 0:
        raise HTTPException(status_code=400, detail="That purchase is not complete.")

    result = await grant_credits(
        current_user.id, data.productId, data.purchaseToken, credits,
        order_id=payload.get("orderId"),
    )
    logger.info("credits %s user=%s product=%s n=%d balance=%d",
                result["reason"], current_user.id, data.productId, credits, result["balance"])
    return result


@api_router.post("/analyze")
async def analyze(data: AnalyzeIn, principal: Principal = Depends(analyze_principal)):
    started = time.monotonic()
    image_count = len(data.images)

    since = datetime.now(timezone.utc) - timedelta(hours=1)
    recent = await db.analysis_logs.count_documents(
        {"user_id": principal.id, "status": 200, "created_at": {"$gte": since}}
    )
    if recent >= ANALYSES_PER_HOUR:
        raise HTTPException(
            status_code=429,
            detail=f"You have reached the limit of {ANALYSES_PER_HOUR} analyses per hour. Please try again later.",
        )

    # Unconfirmed addresses cannot spend anything. This is what makes unlimited
    # throwaway signups expensive to the abuser rather than to us.
    if principal.kind == "user" and REQUIRE_EMAIL_VERIFICATION:
        acct = await db.users.find_one({"_id": ObjectId(principal.id)}, {"email_verified": 1})
        if acct is not None and not acct.get("email_verified", True):
            raise HTTPException(
                status_code=403,
                detail="Please confirm your email address first. Check your inbox for the link.",
                # 403 alone is ambiguous here -- an unactivated device gets one
                # too -- so name the reason in a header the app can branch on
                # without string-matching the message. Additive: the body is
                # unchanged for anything that already reads `detail`.
                headers={"X-Error-Code": "email_not_verified"},
            )

    # Work out how this analysis would be paid for WITHOUT charging yet. Every
    # refusal below has to happen before a credit is taken, or the user loses it
    # without getting an analysis.
    #   "free"   — still inside the free allowance
    #   "credit" — has a balance to spend
    #   "none"   — neither
    #   "device" — activated device, paid offline, not account-gated
    mode = "device"
    if principal.kind == "user":
        lifetime = await db.analysis_logs.count_documents(
            {"user_id": principal.id, "status": 200}
        )
        if lifetime < FREE_ANALYSES:
            mode = "free"
        elif await credit_balance(principal.id) > 0:
            mode = "credit"
        else:
            mode = "none"

    # Monthly ceiling — an abuse bound on usage nobody has paid for. Credits are
    # deliberately exempt: someone who bought 100 of them is entitled to use
    # them, and at ~90% margin their usage pays for itself. Applying the cap to
    # paid analyses would refuse a customer the thing they just bought.
    if ANALYSES_PER_MONTH > 0 and mode != "credit":
        month_start, month_end = month_window()
        this_month = await db.analysis_logs.count_documents(
            {"user_id": principal.id, "status": 200, "created_at": {"$gte": month_start}}
        )
        if this_month >= ANALYSES_PER_MONTH:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"You have used all {ANALYSES_PER_MONTH} analyses included this month. "
                    f"Your allowance resets on {month_end.strftime('%-d %B')}."
                ),
            )

    # Only now take payment. Nothing below this point refuses the request for a
    # reason the caller could have been told about beforehand.
    spent_credit_for: Optional[str] = None
    if mode == "credit":
        if await spend_credit(principal.id):
            # Reserved before calling Gemini so two concurrent requests cannot
            # spend the same credit. _log_analysis returns it if this fails.
            spent_credit_for = principal.id
        else:
            # Lost a race with another request that spent the last credit.
            mode = "none"
    if mode == "none":
        if ENFORCE_PAYWALL:
            raise HTTPException(
                status_code=402,
                detail=(
                    f"You have used your {FREE_ANALYSES} free "
                    f"analys{'is' if FREE_ANALYSES == 1 else 'es'} and have no credits left. "
                    "Buy more credits to continue."
                ),
            )
        # Dry run: what enforcement would have refused, so the effect can be
        # measured before switching it on.
        logger.info("paywall: would block user=%s lifetime=%d free=%d balance=0",
                    principal.id, lifetime, FREE_ANALYSES)

    if not GEMINI_API_KEY:
        logger.error("GEMINI_API_KEY is not set in backend/.env")
        await _log_analysis(principal, image_count, started, 500, spent_credit_for)
        raise HTTPException(status_code=500, detail="AI service configuration error.")

    body = {
        "systemInstruction": {"parts": [{"text": ANALYSIS_SYSTEM}]},
        "contents": [{
            "parts": [{"text": _build_analysis_prompt(data)}] + [
                {"inline_data": {"mime_type": img.mimeType, "data": img.data}} for img in data.images
            ],
        }],
        "generationConfig": {
            "response_mime_type": "application/json",
            "response_schema": GEMINI_RESPONSE_SCHEMA,
            "temperature": 0.4,
        },
    }

    try:
        async with httpx.AsyncClient(timeout=GEMINI_TIMEOUT_SECONDS) as hc:
            resp = await hc.post(
                GEMINI_ENDPOINT,
                headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY},
                json=body,
            )
    except httpx.TimeoutException:
        logger.error("Gemini request timed out")
        await _log_analysis(principal, image_count, started, 504, spent_credit_for)
        raise HTTPException(status_code=504, detail="The analysis took too long. Please try again.")
    except httpx.HTTPError as e:
        logger.error(f"Gemini transport error: {e}")
        await _log_analysis(principal, image_count, started, 502, spent_credit_for)
        raise HTTPException(status_code=502, detail="The AI service is unavailable. Please try again.")

    if resp.status_code != 200:
        # Google's raw message can leak key/project details — never forward it.
        logger.error(f"Gemini HTTP {resp.status_code}: {resp.text[:500]}")
        if resp.status_code in (400, 401, 403):
            code, detail = 500, "AI service configuration error."
        elif resp.status_code == 429:
            code, detail = 429, "AI service is busy. Please try again shortly."
        else:
            code, detail = 502, "The AI service is unavailable. Please try again."
        await _log_analysis(principal, image_count, started, code, spent_credit_for)
        raise HTTPException(status_code=code, detail=detail)

    try:
        payload = resp.json()
        text = "".join(
            part.get("text", "")
            for part in payload["candidates"][0]["content"]["parts"]
        )
        result = _extract_json(text)
    except Exception:
        logger.error(f"Failed to parse Gemini response: {resp.text[:500]}")
        await _log_analysis(principal, image_count, started, 502, spent_credit_for)
        raise HTTPException(status_code=502, detail="The AI returned an invalid response. Please try again.")

    result.setdefault("assessmentPossible", True)
    result.setdefault("moreInfoNeeded", [])
    result.setdefault("redFlags", [])
    await _log_analysis(principal, image_count, started, 200)
    return result


class ReportIn(BaseModel):
    html: str
    filename: Optional[str] = None


@api_router.post("/report/pdf")
async def report_pdf(data: ReportIn, current_user: PublicUser = Depends(get_current_user)):
    """Render the analysis report HTML into a real PDF file."""
    from xhtml2pdf import pisa
    buf = io.BytesIO()
    # pisa.CreatePDF is synchronous and CPU-bound: a report with the four photos
    # the app allows takes ~1s. Called directly from this async endpoint it would
    # block the worker's event loop for that long, stalling every other request
    # on the worker — including /api/health, which the proxy and the container
    # healthcheck poll. Render it on a thread instead.
    result = await run_in_threadpool(pisa.CreatePDF, io.StringIO(data.html), dest=buf)
    if result.err:
        raise HTTPException(status_code=500, detail="Could not render the PDF report.")

    name = re.sub(r"[^A-Za-z0-9._-]", "-", data.filename or "DermaLens-Report.pdf")
    if not name.lower().endswith(".pdf"):
        name = f"{name}.pdf"

    return Response(
        content=buf.getvalue(),
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )




# ---------------------------------------------------------------------------
# Account deletion (in-app + public web page) and subscription status
# ---------------------------------------------------------------------------
def _email_hash(email: str) -> str:
    """One-way, unsalted-by-design hash so a deletion record can be matched to a
    later request about the same address without storing the address itself."""
    return hashlib.sha256(normalized_email(email).encode()).hexdigest()


async def _send_admin_email(subject: str, html: str) -> bool:
    return await send_email(admin_recipients(), subject, html)


async def _delete_user_account(user: dict, source: str) -> dict:
    """Hard-deletes the account and everything that identifies the person.

    Deleted:        users, activation_requests (legacy), email_verifications, credit_balances,
                    subscriptions (legacy verification snapshots)
    De-identified:  analysis_logs (user_id removed), credit_purchases (user_id removed, token
                    kept — see below), activated_devices (name/email removed)
    Retained:       one account_deletions record = sha256(email) + timestamp, auto-expired by a
                    TTL index after DELETION_RECORD_RETENTION_DAYS (legal / fraud / billing disputes).
    Photos, scans, notes and reports never reach this server — the app removes them locally.

    Unused credits are forfeited, which is what the app's delete dialog promises.
    """
    user_id = str(user["_id"])
    email = user["email"]
    now = datetime.now(timezone.utc)

    # Legacy: offline device activation was removed, but rows predating that are
    # still personal data and still have to go when the account does.
    await db.activation_requests.delete_many({"user_id": user_id})
    # Legacy: rows from the subscription model this app no longer uses.
    await db.subscriptions.delete_many({"user_id": user_id})
    # A pending verification token must not outlive the account it would verify.
    await db.email_verifications.delete_many({"user_id": user_id})
    # The balance goes with the account; the delete dialog warns the credits are lost.
    await db.credit_balances.delete_many({"user_id": user_id})
    # credit_purchases is de-identified, never deleted: its unique purchase_token is the
    # only thing stopping one Play purchase from being credited twice, so dropping these
    # rows would let a deleted-then-recreated account re-redeem every past purchase.
    await db.credit_purchases.update_many(
        {"user_id": user_id},
        {"$set": {"user_id": None, "deleted_user": True}},
    )
    # Legacy, same reason: these rows name whoever activated the device.
    await db.activated_devices.update_many(
        {"activated_by_email": email},
        {"$unset": {"activated_by_email": "", "activated_by_name": ""}, "$set": {"activator_deleted_at": now}},
    )
    await db.analysis_logs.update_many(
        {"user_id": user_id},
        {"$set": {"user_id": None, "deleted_user": True}},
    )
    await db.users.delete_one({"_id": user["_id"]})
    await db.account_deletions.insert_one({
        "email_hash": _email_hash(email),
        "deleted_at": now,
        "source": source,
    })
    logger.info(f"Account deleted (source={source}, user_id={user_id})")
    return {"deleted": True, "deleted_at": now.isoformat()}


DELETION_ATTEMPT_WINDOW_MINUTES = 15
DELETION_ATTEMPT_LIMIT = 8


async def _throttle_deletion_attempts(email: str) -> None:
    """The public page has no login, so failed password guesses are capped per address."""
    since = datetime.now(timezone.utc) - timedelta(minutes=DELETION_ATTEMPT_WINDOW_MINUTES)
    failed = await db.deletion_attempts.count_documents({"email_hash": _email_hash(email), "created_at": {"$gte": since}})
    if failed >= DELETION_ATTEMPT_LIMIT:
        raise HTTPException(status_code=429, detail="Too many attempts. Please wait a few minutes and try again.")


async def _record_failed_deletion_attempt(email: str) -> None:
    try:
        await db.deletion_attempts.insert_one({"email_hash": _email_hash(email), "created_at": datetime.now(timezone.utc)})
    except Exception as e:
        logger.error(f"deletion_attempts write failed: {e}")


class AccountDeleteIn(BaseModel):
    password: str = Field(min_length=1, max_length=128)


class AccountDeletionByCredentialsIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class AccountDeletionRequestIn(BaseModel):
    email: EmailStr
    note: Optional[str] = Field(default=None, max_length=500)


@api_router.post("/account/delete")
async def delete_my_account(data: AccountDeleteIn, current_user: PublicUser = Depends(get_current_user)):
    """In-app deletion. The signed-in user re-authenticates with their password."""
    user = await db.users.find_one({"_id": ObjectId(current_user.id)})
    if not user:
        raise HTTPException(status_code=404, detail="Account not found.")
    if not await verify_password(data.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="That password is incorrect.")
    return await _delete_user_account(user, source="app")


@api_router.post("/account-deletion")
async def delete_account_by_credentials(data: AccountDeletionByCredentialsIn):
    """Web-page deletion (Google Play "Account deletion URL"): no app, no token — email + password."""
    email = normalized_email(str(data.email))
    await _throttle_deletion_attempts(email)
    user = await db.users.find_one({"email": email})
    if not user:
        await _record_failed_deletion_attempt(email)
        raise HTTPException(status_code=404, detail="No account exists for that email address.")
    if not await verify_password(data.password, user["password_hash"]):
        await _record_failed_deletion_attempt(email)
        raise HTTPException(status_code=401, detail="The email or password is incorrect.")
    return await _delete_user_account(user, source="web")


@api_router.post("/account-deletion/request", status_code=202)
async def request_account_deletion(data: AccountDeletionRequestIn):
    """For people who cannot sign in. Recorded and emailed to the admin for manual processing
    (verify ownership of the address, then delete within 30 days)."""
    from html import escape

    email = normalized_email(str(data.email))
    note = (data.note or "").strip()
    exists = bool(await db.users.find_one({"email": email}, {"_id": 1}))
    await db.account_deletion_requests.insert_one({
        "email": email,
        "note": note,
        "account_exists": exists,
        "status": "open",
        "created_at": datetime.now(timezone.utc),
    })
    await _send_admin_email(
        subject=f"Account deletion request — {email}",
        html=(
            '<table role="presentation" width="100%" style="font-family:Arial,sans-serif;color:#111814"><tr><td style="padding:24px">'
            f'<h2 style="margin:0 0 8px">Account deletion request</h2>'
            f'<p style="margin:0 0 16px;color:#5C7066">Submitted from the {escape(EMAIL_FROM_NAME)} account-deletion web page.</p>'
            f'<p><strong>Email:</strong> {escape(email)}<br/><strong>Account exists:</strong> {"yes" if exists else "no"}</p>'
            + (f'<p><strong>Note:</strong> {escape(note)}</p>' if note else '')
            + '<p style="font-size:13px;color:#5C7066">Verify the requester controls this address, then delete the account '
              '(POST /api/account-deletion with their credentials, or remove the user document) within 30 days and mark the '
              'request closed in account_deletion_requests.</p></td></tr></table>'
        ),
    )
    # Always 202 — never reveal whether an account exists to an unauthenticated caller.
    return {"status": "received"}


@api_router.get("/account-deletion", response_class=HTMLResponse)
async def account_deletion_page():
    return HTMLResponse(content=render_account_deletion_page(api_base="", support_email=SUPPORT_EMAIL))


@api_router.get("/privacy-policy", response_class=HTMLResponse)
async def privacy_policy_page():
    from markdown_it import MarkdownIt

    md_path = ROOT_DIR / "static" / "privacy-policy.md"
    try:
        text = md_path.read_text(encoding="utf-8")
    except Exception:
        raise HTTPException(status_code=404, detail="Privacy policy not found.")
    deletion_url = f"{PUBLIC_BASE_URL}/api/account-deletion" if PUBLIC_BASE_URL else "/api/account-deletion"
    text = (
        text.replace("{{SUPPORT_EMAIL}}", SUPPORT_EMAIL or "the support address on our Google Play listing")
        .replace("{{DELETION_URL}}", deletion_url)
    )
    body = MarkdownIt("commonmark", {"html": False}).enable("table").render(text)
    return HTMLResponse(content=render_privacy_policy_page(body, api_base=""))


# --- Google Play purchase verification (required to sell credits) ----------------------------

_play_token_cache: dict = {"token": "", "expires": 0.0}


def _load_play_credentials():
    """Service-account JSON, either inline or a file path. None when not configured."""
    raw = PLAY_SERVICE_ACCOUNT_JSON.strip()
    if not raw:
        return None
    from google.oauth2 import service_account

    scopes = ["https://www.googleapis.com/auth/androidpublisher"]
    if raw.startswith("{"):
        return service_account.Credentials.from_service_account_info(json.loads(raw), scopes=scopes)
    return service_account.Credentials.from_service_account_file(raw, scopes=scopes)


def _play_access_token_sync() -> str:
    if _play_token_cache["token"] and time.time() < _play_token_cache["expires"]:
        return _play_token_cache["token"]
    from google.auth.transport.requests import Request

    creds = _load_play_credentials()
    creds.refresh(Request())
    _play_token_cache["token"] = creds.token
    _play_token_cache["expires"] = time.time() + 50 * 60
    return creds.token


@api_router.get("/billing/usage")
async def billing_usage(current_user: PublicUser = Depends(get_current_user)):
    """How many successful analyses this ACCOUNT has run, ever. The app compares it with its
    on-device counter (max of the two) so the free analysis survives uninstall/reinstall and
    cannot be re-earned by signing in again."""
    used = await db.analysis_logs.count_documents({"user_id": current_user.id, "status": 200})
    month_start, month_end = month_window()
    this_month = await db.analysis_logs.count_documents(
        {"user_id": current_user.id, "status": 200, "created_at": {"$gte": month_start}}
    )
    return {
        "analyses_used": used,
        "free_analyses": FREE_ANALYSES,
        "paywall_enforced": ENFORCE_PAYWALL,
        "email_verification_required": REQUIRE_EMAIL_VERIFICATION,
        "credit_balance": await credit_balance(current_user.id),
        # 0 means no monthly ceiling is configured.
        "monthly_used": this_month,
        "monthly_limit": ANALYSES_PER_MONTH,
        "monthly_remaining": (max(0, ANALYSES_PER_MONTH - this_month) if ANALYSES_PER_MONTH else None),
        "monthly_resets_at": month_end.isoformat(),
    }




# ---------------------------------------------------------------------------
@api_router.get("/")
async def root():
    return {"message": "DermaLens AI API"}


@api_router.get("/health")
async def health():
    """Liveness + dependency check for the container healthcheck and reverse proxy.
    Returns 503 when MongoDB is unreachable so a self-hosted deploy fails loudly."""
    checks = {
        "mongo": False,
        "gemini_key": bool(GEMINI_API_KEY),
        "email": describe_config(),
    }
    try:
        await client.admin.command("ping")
        checks["mongo"] = True
    except Exception as e:
        logger.error(f"Health check: MongoDB unreachable: {e}")
        return Response(
            content=json.dumps({"status": "unhealthy", "checks": checks}),
            status_code=503,
            media_type="application/json",
        )
    return {"status": "ok", "checks": checks}


app.include_router(api_router)

# Browsers enforce CORS; the mobile app does not send an Origin header and is
# unaffected either way. Restrict this to your own web origins once the web build
# is deployed — "*" is only a safe default because auth uses Bearer tokens in a
# header rather than cookies.
app.add_middleware(
    CORSMiddleware,
    allow_credentials=CORS_ALLOW_ORIGINS != ["*"],
    allow_origins=CORS_ALLOW_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
async def startup():
    await db.users.create_index("email", unique=True)
    # Keeps the hourly rate-limit count fast as the log grows.
    await db.analysis_logs.create_index([("user_id", 1), ("created_at", -1)])
    await db.analysis_logs.create_index([("activation_device_id", 1), ("created_at", -1)])
    # Deletion records and throttling entries expire on their own.
    await db.account_deletions.create_index(
        "deleted_at", expireAfterSeconds=DELETION_RECORD_RETENTION_DAYS * 24 * 3600
    )
    await db.deletion_attempts.create_index("created_at", expireAfterSeconds=DELETION_ATTEMPT_WINDOW_MINUTES * 60)
    await db.email_verifications.create_index("token_hash", unique=True)
    # The unique token is what makes a replayed purchase impossible to double-credit.
    await db.credit_purchases.create_index("purchase_token", unique=True)
    await db.credit_purchases.create_index([("user_id", 1), ("verified_at", -1)])
    await db.credit_balances.create_index("user_id", unique=True)
    # Tokens clean themselves up; the TTL is a backstop for ones never used.
    await db.email_verifications.create_index(
        "expires_at", expireAfterSeconds=EMAIL_VERIFICATION_TTL_HOURS * 3600
    )


@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()
