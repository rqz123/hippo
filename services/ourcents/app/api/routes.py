"""
OurCents REST API routes.

Wraps the existing service layer (services/, domain/, storage/) in FastAPI endpoints.
Business logic lives entirely in those layers — this file only handles
HTTP request/response plumbing and auth.
"""

import logging
import os
import re
import sys
import uuid as _uuid

import httpx

logger = logging.getLogger("ourcents.routes")
from datetime import date, datetime, timedelta
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, Response, UploadFile, status
from pydantic import BaseModel

# Ensure shared package is importable (monorepo root on path)
_monorepo_root = os.path.join(os.path.dirname(__file__), "..", "..", "..", "..")
if _monorepo_root not in sys.path:
    sys.path.insert(0, _monorepo_root)

from shared.auth import TokenPayload, create_access_token, make_verify_token

# Import service classes — sys.path is patched in main.py so bare imports work
from services.auth_service import AuthService
from services.dashboard_service import DashboardService
from services.receipt_ingestion_service import ReceiptIngestionService
from services.classification_rules_service import ClassificationRulesService
from models.schema import ExpenseCategory, DeductionType

router = APIRouter()
verify_token = make_verify_token("/api/ourcents/auth/login")

_DEFAULT_CURRENCY = os.environ.get("OURCENTS_DEFAULT_CURRENCY", "USD")
_CURRENCY_SYMBOLS: dict[str, str] = {
    "USD": "$", "CNY": "¥", "EUR": "€", "GBP": "£", "HKD": "HK$", "JPY": "¥",
}


def _entity_amount(value) -> Optional[float]:
    """An amount entity as a number: 20, "20", "$20", "15.5元" → float; None when there is none."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    m = re.search(r"\d+(?:\.\d+)?", str(value or ""))
    return float(m.group(0)) if m else None


def _fmt_amount(amount: float, currency: str) -> str:
    sym = _CURRENCY_SYMBOLS.get(currency, currency)
    return f"{sym}{amount:.2f}"


HIPPO_API_KEY = os.environ.get("OURCENTS_API_KEY", "") or os.environ.get("HIPPO_API_KEY", "")


def _verify_hippo_key(x_hippo_api_key: str | None = Header(default=None)) -> None:
    if not HIPPO_API_KEY or x_hippo_api_key != HIPPO_API_KEY:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Hippo API key")


# ─────────────────────────────────────────────────────
# Dependency helpers
# ─────────────────────────────────────────────────────

def get_db(request: Request):
    return request.app.state.db


def get_file_storage(request: Request):
    return request.app.state.file_storage


# ─────────────────────────────────────────────────────
# Auth — public endpoints
# ─────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: int
    family_id: int
    username: str
    family_name: str
    is_admin: bool


class RegisterRequest(BaseModel):
    family_name: str
    admin_username: str
    admin_email: str
    admin_password: str


@router.post("/auth/login", response_model=LoginResponse)
def login(body: LoginRequest, db=Depends(get_db)):
    auth_svc = AuthService(db)
    user_info = auth_svc.authenticate(body.username, body.password)
    if user_info is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )
    token = create_access_token(
        subject=user_info["username"],
        extra_claims={
            "user_id": user_info["user_id"],
            "family_id": user_info["family_id"],
        },
    )
    return LoginResponse(
        access_token=token,
        user_id=user_info["user_id"],
        family_id=user_info["family_id"],
        username=user_info["username"],
        family_name=user_info["family_name"],
        is_admin=user_info["is_admin"],
    )


@router.post("/auth/register", status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest, db=Depends(get_db)):
    auth_svc = AuthService(db)
    try:
        family_id, user_id = auth_svc.create_family_with_admin(
            family_name=body.family_name,
            admin_username=body.admin_username,
            admin_email=body.admin_email,
            admin_password=body.admin_password,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    return {"family_id": family_id, "user_id": user_id}


# ─────────────────────────────────────────────────────
# Dashboard
# ─────────────────────────────────────────────────────

@router.get("/dashboard")
def get_dashboard(
    period: str = "month",
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
):
    family_id = payload.family_id
    if family_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family context in token")
    svc = DashboardService(db)
    try:
        return svc.get_period_dashboard(family_id, period)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/dashboard/stats")
def get_dashboard_stats(
    year: Optional[int] = None,
    month: Optional[int] = None,
    include_pending: bool = False,
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
):
    """Counts and totals for a year or one month: by month, by year, by category, by store."""
    from services.dashboard_service import receipt_stats
    family_id = payload.family_id
    if family_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family context in token")
    if month is not None and not 1 <= month <= 12:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="month must be 1-12")
    return receipt_stats(db, family_id, year, month, include_pending)


@router.get("/dashboard/summary")
def get_dashboard_summary(
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
):
    family_id = payload.family_id
    if family_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family context in token")
    svc = DashboardService(db)
    return svc.get_family_dashboard(family_id)


# ─────────────────────────────────────────────────────
# Receipts
# ─────────────────────────────────────────────────────

@router.get("/receipts")
def list_receipts(
    status_filter: Optional[str] = None,
    category: Optional[str] = None,
    days_back: Optional[int] = None,
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
):
    family_id = payload.family_id
    if family_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family context in token")

    query = """
        SELECT r.id, r.merchant_name, r.purchase_date, r.total_amount,
               r.currency, r.category, r.status, r.confidence_score,
               r.doubts, r.read_by, u.username, uf.storage_path
        FROM receipts r
        JOIN users u ON u.id = r.user_id
        JOIN upload_files uf ON uf.id = r.upload_file_id
        WHERE r.family_id = ?
    """
    params: list = [family_id]

    if days_back:
        from datetime import datetime, timedelta
        cutoff = (datetime.utcnow() - timedelta(days=days_back)).date().isoformat()
        query += " AND r.purchase_date >= ?"
        params.append(cutoff)

    if category:
        query += " AND r.category = ?"
        params.append(category)

    if status_filter == "pending":
        query += " AND r.status IN (?, ?, ?)"
        params.extend(["pending", "pending_confirmation", "duplicate_suspected"])
    elif status_filter:
        query += " AND r.status = ?"
        params.append(status_filter)

    query += " ORDER BY r.created_at DESC"

    with db.get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(query, params)
        rows = [dict(row) for row in cursor.fetchall()]
    return rows


@router.post("/receipts/queue")
async def queue_receipt(
    file: UploadFile = File(...),
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
    file_storage=Depends(get_file_storage),
):
    """Bulk upload: store the photo and queue it for reading (returns at once)."""
    if payload.family_id is None or payload.user_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family/user context in token")
    from services import receipt_queue
    content = await file.read()
    if not content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty file")
    try:
        return receipt_queue.enqueue(db, file_storage, payload.family_id, payload.user_id,
                                     file.filename or "receipt.jpg", content, file.content_type or "image/jpeg")
    except Exception as exc:  # e.g. not an image
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Cannot store {file.filename}: {exc}")


@router.get("/receipts/queue")
def receipt_queue_status(payload: TokenPayload = Depends(verify_token), db=Depends(get_db)):
    """Queued photos of the family, newest first, with counts per status."""
    from services import receipt_queue
    return receipt_queue.listing(db, payload.family_id)


@router.get("/receipts/{receipt_id}")
def get_receipt(
    receipt_id: int,
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
    file_storage=Depends(get_file_storage),
):
    family_id = payload.family_id
    if family_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family context in token")
    svc = ReceiptIngestionService(db, file_storage)
    details = svc.get_receipt_details(family_id, receipt_id)
    if details is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Receipt not found")
    return details


@router.get("/receipts/{receipt_id}/image")
def get_receipt_image(
    receipt_id: int,
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
    file_storage=Depends(get_file_storage),
):
    from fastapi.responses import Response as FastResponse
    family_id = payload.family_id
    if family_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family context in token")
    with db.get_connection() as conn:
        row = conn.execute(
            """SELECT uf.storage_path, uf.mime_type
               FROM receipts r JOIN upload_files uf ON uf.id = r.upload_file_id
               WHERE r.id = ? AND r.family_id = ?""",
            (receipt_id, family_id),
        ).fetchone()
    if not row or not row["storage_path"]:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image not found")
    data = file_storage.get_file(row["storage_path"])
    if data is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Image file missing")
    mime = row["mime_type"] or "image/jpeg"
    return FastResponse(content=data, media_type=mime)


@router.post("/receipts/upload")
async def upload_receipt(
    file: UploadFile = File(...),
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
    file_storage=Depends(get_file_storage),
):
    family_id = payload.family_id
    user_id = payload.user_id
    if family_id is None or user_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family/user context in token")

    content = await file.read()
    mime_type = file.content_type or "image/jpeg"

    svc = ReceiptIngestionService(db, file_storage)
    upload_status, receipt_id, extra = await svc.process_receipt_upload(
        family_id=family_id,
        user_id=user_id,
        file_content=content,
        filename=file.filename or "upload",
        mime_type=mime_type,
    )

    return {
        "status": upload_status,
        "receipt_id": receipt_id,
        "info": extra,
    }


@router.post("/receipts/{receipt_id}/cloud-check")
async def cloud_check_receipt(
    receipt_id: int,
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
    file_storage=Depends(get_file_storage),
):
    """Read one receipt again with the cloud model (GPT-5.6 Terra). Only on a person's request:
    the photo leaves this device."""
    family_id = payload.family_id
    if family_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family context in token")
    if not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="OPENAI_API_KEY is not set")
    svc = ReceiptIngestionService(db, file_storage)
    try:
        return await svc.cloud_check(family_id, receipt_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    except Exception as exc:
        logger.exception("Cloud check failed receipt_id=%s", receipt_id)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=f"Cloud check failed: {exc}")


class ConfirmReceiptRequest(BaseModel):
    merchant_name: str
    purchase_date: date
    total_amount: float
    category: str
    is_deductible: bool = False
    deduction_type: str = "none"
    deduction_evidence: str = ""
    items: Optional[List[dict]] = None
    notes: str = ""


@router.post("/receipts/{receipt_id}/confirm", status_code=status.HTTP_204_NO_CONTENT)
def confirm_receipt(
    receipt_id: int,
    body: ConfirmReceiptRequest,
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
    file_storage=Depends(get_file_storage),
):
    family_id = payload.family_id
    if family_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family context in token")

    try:
        category_enum = ExpenseCategory(body.category)
        deduction_type_enum = DeductionType(body.deduction_type)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))

    svc = ReceiptIngestionService(db, file_storage)
    try:
        svc.confirm_receipt(
            family_id=family_id,
            receipt_id=receipt_id,
            merchant_name=body.merchant_name,
            purchase_date_value=body.purchase_date,
            total_amount=body.total_amount,
            category=category_enum,
            is_deductible=body.is_deductible,
            deduction_type=deduction_type_enum,
            deduction_evidence=body.deduction_evidence,
            items=body.items,
            notes=body.notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.delete("/receipts/{receipt_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_receipt(
    receipt_id: int,
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
    file_storage=Depends(get_file_storage),
):
    family_id = payload.family_id
    if family_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family context in token")
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT id, upload_file_id FROM receipts WHERE id = ? AND family_id = ?",
            (receipt_id, family_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Receipt not found")
        upload_file_id = row["upload_file_id"]
        # ON DELETE CASCADE removes receipt_items and receipt_deductions automatically.
        conn.execute("DELETE FROM receipts WHERE id = ?", (receipt_id,))
        if upload_file_id:
            file_row = conn.execute(
                "SELECT storage_path FROM upload_files WHERE id = ?", (upload_file_id,)
            ).fetchone()
            conn.execute("DELETE FROM upload_files WHERE id = ?", (upload_file_id,))
            if file_row and file_row["storage_path"]:
                file_storage.delete_file(file_row["storage_path"])
        conn.commit()


@router.delete("/hippo/admin/clear", status_code=204, dependencies=[Depends(_verify_hippo_key)])
def admin_clear_data(db=Depends(get_db)):
    """Clear all receipts and income entries. Preserves users, families, Hippo links, and budgets."""
    with db.get_connection() as conn:
        conn.execute("DELETE FROM receipt_deductions")
        conn.execute("DELETE FROM receipt_items")
        conn.execute("DELETE FROM upload_files")
        conn.execute("DELETE FROM receipts")
        conn.execute("DELETE FROM income_entries")
        conn.commit()
    return Response(status_code=204)


# ─────────────────────────────────────────────────────
# Settings — classification rules
# ─────────────────────────────────────────────────────

@router.get("/settings/rules")
def get_rules(
    payload: TokenPayload = Depends(verify_token),
    db=Depends(get_db),
):
    family_id = payload.family_id
    if family_id is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="No family context in token")
    svc = ClassificationRulesService(db)
    return {
        "merchant_aliases": svc.list_merchant_aliases(family_id),
        "category_rules": svc.list_category_rules(family_id),
    }


# ─────────────────────────────────────────────────────
# Hippo identity mapping — Hippo user/family ids → OurCents ids (auto-provisioned)
# ─────────────────────────────────────────────────────

def _resolve_hippo_identity(db, hippo_user_id: str, hippo_family_id: str | None,
                             display_name: str | None = None) -> tuple[int, int]:
    """Return (ourcents_user_id, ourcents_family_id), creating them on first use.

    Every Hippo family gets one OurCents family; every Hippo user gets one OurCents
    user (no password login — access is via Hippo). Users without an Hippo family get
    a personal OurCents family keyed by their user id.
    """
    fam_key = hippo_family_id or f"solo:{hippo_user_id}"
    with db.get_connection() as conn:
        link = conn.execute(
            "SELECT user_id, family_id FROM hippo_links WHERE hippo_user_id=?", (hippo_user_id,)
        ).fetchone()
        fam = conn.execute(
            "SELECT family_id FROM hippo_families WHERE hippo_family_id=?", (fam_key,)
        ).fetchone()
        if fam:
            family_id = fam["family_id"]
        else:
            cur = conn.execute("INSERT INTO families (name) VALUES (?)", (f"Hippo {fam_key}",))
            family_id = cur.lastrowid
            conn.execute(
                "INSERT INTO hippo_families (hippo_family_id, family_id) VALUES (?, ?)",
                (fam_key, family_id),
            )
        if link and link["family_id"] == family_id:
            return link["user_id"], family_id
        if link:
            user_id = link["user_id"]
            conn.execute("UPDATE hippo_links SET family_id=?, hippo_family_id=? WHERE hippo_user_id=?",
                         (family_id, fam_key, hippo_user_id))
        else:
            cur = conn.execute(
                "INSERT INTO users (username, email, password_hash) VALUES (?, ?, ?)",
                (hippo_user_id, f"{hippo_user_id}@hippo.local", "!hippo-managed"),
            )
            user_id = cur.lastrowid
            conn.execute(
                "INSERT INTO hippo_links (hippo_user_id, hippo_family_id, user_id, family_id, display_name) "
                "VALUES (?, ?, ?, ?, ?)",
                (hippo_user_id, fam_key, user_id, family_id, display_name),
            )
        has_admin = conn.execute(
            "SELECT 1 FROM family_members WHERE family_id=? AND role='admin'", (family_id,)
        ).fetchone()
        conn.execute(
            "INSERT OR IGNORE INTO family_members (family_id, user_id, role) VALUES (?, ?, ?)",
            (family_id, user_id, "member" if has_admin else "admin"),
        )
    return user_id, family_id


class WebTokenRequest(BaseModel):
    hippo_family_id: str


@router.post("/hippo/web-token", dependencies=[Depends(_verify_hippo_key)])
def hippo_web_token(body: WebTokenRequest, db=Depends(get_db)):
    """Issue an OurCents JWT for the Hippo web admin, scoped to an Hippo family."""
    with db.get_connection() as conn:
        fam = conn.execute(
            "SELECT family_id FROM hippo_families WHERE hippo_family_id=?", (body.hippo_family_id,)
        ).fetchone()
        if fam:
            family_id = fam["family_id"]
        else:
            cur = conn.execute("INSERT INTO families (name) VALUES (?)", (f"Hippo {body.hippo_family_id}",))
            family_id = cur.lastrowid
            conn.execute("INSERT INTO hippo_families (hippo_family_id, family_id) VALUES (?, ?)",
                         (body.hippo_family_id, family_id))
        admin_row = conn.execute(
            "SELECT u.id, u.username FROM family_members fm JOIN users u ON u.id = fm.user_id "
            "WHERE fm.family_id=? ORDER BY fm.role='admin' DESC, fm.id LIMIT 1", (family_id,)
        ).fetchone()
        if admin_row is None:
            username = f"web:{body.hippo_family_id}"
            cur = conn.execute("INSERT INTO users (username, email, password_hash) VALUES (?, ?, ?)",
                               (username, f"{username}@hippo.local", "!hippo-managed"))
            user_id = cur.lastrowid
            conn.execute("INSERT INTO family_members (family_id, user_id, role) VALUES (?, ?, 'admin')",
                         (family_id, user_id))
        else:
            user_id, username = admin_row["id"], admin_row["username"]
    token = create_access_token(subject=username, extra_claims={"user_id": user_id, "family_id": family_id})
    return {"access_token": token, "user_id": user_id, "family_id": family_id}


# ─────────────────────────────────────────────────────
# ASI (Hippo Service Interface) endpoints
# ─────────────────────────────────────────────────────

class HippoExecuteRequest(BaseModel):
    request_id: str
    user_id: str                       # Hippo user id (usr_...)
    family_id: Optional[str] = None    # Hippo family id (fam_...)
    user_name: Optional[str] = None
    source: str = "telegram"
    intent: str
    entities: dict[str, Any] = {}
    session: dict = {}
    timestamp: str = ""


class HippoExecuteResponse(BaseModel):
    request_id: str
    status: str
    message: str = ""
    data: Optional[Any] = None
    error_code: Optional[str] = None
    quick_replies: list[str] = []


@router.get("/health")
def health():
    return {"service": "ourcents", "status": "ok", "version": "1.0.0"}


@router.get("/hippo/capabilities", dependencies=[Depends(_verify_hippo_key)])
def capabilities():
    return {
        "service": "ourcents",
        "display_name": "OurCents Family Finance",
        "capabilities": [
            {
                "intent": "add_expense",
                "description": "Record an expense",
                "required_entities": [{"name": "amount", "type": "float", "prompt": "How much did you spend?"}],
                "optional_entities": [
                    {"name": "category", "type": "string", "prompt": "Category?"},
                    {"name": "date", "type": "date", "prompt": "Date (default: today)"},
                ],
            },
            {"intent": "add_income", "description": "Record income"},
            {"intent": "get_balance", "description": "Query this month's balance"},
            {"intent": "monthly_report", "description": "Monthly spending report"},
            {"intent": "spending_summary", "description": "Receipts and spending this month and this year"},
            {
                "intent": "set_budget",
                "description": "Set a monthly spending budget for a category",
                "required_entities": [{"name": "amount", "type": "float", "prompt": "What is the budget amount?"}],
                "optional_entities": [{"name": "category", "type": "string", "prompt": "Which category? (food/transport/shopping/medical/overall)"}],
            },
            {
                "intent": "process_receipt_image",
                "description": "Process a receipt image through AI OCR and store the expense",
                "required_entities": [
                    {"name": "image_data", "type": "string", "prompt": "Base64-encoded image bytes"},
                    {"name": "mime_type", "type": "string", "prompt": "Image MIME type"},
                ],
                "optional_entities": [
                    {"name": "filename", "type": "string", "prompt": "Original filename"},
                    {"name": "caption", "type": "string", "prompt": "User caption accompanying the image"},
                ],
            },
        ],
    }


@router.post("/hippo/execute", response_model=HippoExecuteResponse, dependencies=[Depends(_verify_hippo_key)])
async def hippo_execute(req: HippoExecuteRequest, db=Depends(get_db), file_storage=Depends(get_file_storage)):
    try:
        _uid, _fid = _resolve_hippo_identity(db, req.user_id, req.family_id, req.user_name)
    except Exception:
        logger.exception("Hippo identity mapping failed for %s", req.user_id)
        return HippoExecuteResponse(
            request_id=req.request_id, status="error", error_code="SERVICE_ERROR",
            message="OurCents is not available right now. Please try again.",
        )
    row = {"user_id": _uid, "family_id": _fid}
    who = req.user_name or "Hippo"
    family_id = row["family_id"]
    user_id = row["user_id"]
    dash_svc = DashboardService(db)

    if req.intent == "spending_summary":
        from services.dashboard_service import receipt_stats
        today = date.today()
        month = receipt_stats(db, family_id, today.year, today.month)
        year = receipt_stats(db, family_id, today.year)
        cur = "USD"

        def line(label, st):
            return f"{label}: {_fmt_amount(st['summary']['total'], cur)} ({st['summary']['count']} receipts)"

        lines = [line(today.strftime("%B %Y"), month), line(f"{today.year} so far", year)]
        cats = [c for c in year["by_category"] if c["total"]][:4]
        if cats:
            lines.append("Top categories this year: " + ", ".join(
                f"{c['category'].capitalize()} {_fmt_amount(c['total'], cur)}" for c in cats))
        busy = [m for m in year["by_month"] if m["count"]]
        if busy:
            lines.append("Per month: " + " · ".join(
                f"{date(today.year, m['month'], 1):%b} {_fmt_amount(m['total'], cur)}" for m in busy[-6:]))
        if year["waiting_for_confirmation"]:
            lines.append(f"⚠️ {year['waiting_for_confirmation']} receipt(s) waiting for confirmation "
                         "(not counted) — web app → Receipts.")
        return HippoExecuteResponse(request_id=req.request_id, status="success", message="\n".join(lines))

    if req.intent == "get_balance":
        try:
            scope = (req.entities or {}).get("scope", "family")
            period_name = (req.entities or {}).get("period", "current_month")

            # Map period names to dashboard period keys
            dash_period = "last_month" if period_name == "last_month" else "month"
            query_user_id = user_id if scope == "personal" else None

            data = dash_svc.get_period_dashboard(family_id, dash_period, user_id=query_user_id)
            expense_total = data['total_amount']

            # Income: scoped the same way
            start_iso = data['start_date'].date().isoformat()
            end_iso = data['end_date'].date().isoformat()
            income_filter = "AND user_id=?" if scope == "personal" else ""
            income_params = (family_id, start_iso, end_iso) + ((user_id,) if scope == "personal" else ())
            with db.get_connection() as conn:
                income_row = conn.execute(
                    f"SELECT COALESCE(SUM(amount), 0) AS total FROM income_entries "
                    f"WHERE family_id=? AND income_date BETWEEN ? AND ? {income_filter}",
                    income_params,
                ).fetchone()
            income_total = income_row["total"] if income_row else 0.0
            net = income_total - expense_total
            sign = "+" if net >= 0 else ""

            period_label = "Last month" if period_name == "last_month" else "This month"
            scope_label = "my" if scope == "personal" else "family"
            msg = (
                f"{period_label} — {scope_label} balance\n"
                f"  Income:   ¥{income_total:.2f}\n"
                f"  Expenses: ¥{expense_total:.2f} ({data['receipt_count']} receipts)\n"
                f"  Net:      {sign}¥{net:.2f}"
            )
            top = list(data.get("category_breakdown", {}).items())[:3]
            if top:
                msg += "\nTop categories: " + ", ".join(f"{k} ¥{v:.0f}" for k, v in top)
            # Budget progress only for current-month family view (budgets are family-wide)
            if scope != "personal" and period_name != "last_month":
                with db.get_connection() as conn:
                    budget_rows = conn.execute(
                        "SELECT category, amount FROM budgets WHERE family_id=? AND period='monthly'",
                        (family_id,),
                    ).fetchall()
                if budget_rows:
                    cat_breakdown = data.get("category_breakdown", {})
                    budget_lines = []
                    for brow in budget_rows:
                        cat = brow["category"]
                        budget_amt = brow["amount"]
                        spent = cat_breakdown.get(cat, 0.0)
                        pct = int(spent / budget_amt * 100) if budget_amt else 0
                        budget_lines.append(f"  {cat}: ¥{spent:.0f}/¥{budget_amt:.0f} ({pct}%)")
                    msg += "\nBudgets:\n" + "\n".join(budget_lines)
            return HippoExecuteResponse(
                request_id=req.request_id, status="success", message=msg,
            )
        except Exception:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="SERVICE_ERROR", message="Could not load the balance, please try again.",
            )

    if req.intent == "monthly_report":
        try:
            data = dash_svc.get_family_dashboard(family_id)
            today = date.today()
            month_start = today.replace(day=1).isoformat()
            with db.get_connection() as conn:
                inc_row = conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS cnt "
                    "FROM income_entries WHERE family_id=? AND income_date >= ?",
                    (family_id, month_start),
                ).fetchone()
            income_total = inc_row["total"] if inc_row else 0.0
            income_cnt = inc_row["cnt"] if inc_row else 0
            net = income_total - data.total_expenses_month
            sign = "+" if net >= 0 else ""
            msg = (
                f"Monthly report\n"
                f"  Income:     ¥{income_total:.2f} ({income_cnt} txns)\n"
                f"  Expense:    ¥{data.total_expenses_month:.2f} / this week ¥{data.total_expenses_week:.2f}\n"
                f"  Net:        {sign}¥{net:.2f}\n"
                f"  Deductible: ¥{data.deductible_amount_month:.2f}"
            )
            return HippoExecuteResponse(
                request_id=req.request_id, status="success", message=msg,
            )
        except Exception:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="SERVICE_ERROR", message="Report generation failed, please try again.",
            )

    if req.intent == "add_expense":
        amount = _entity_amount(req.entities.get("amount"))
        if not amount:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INSUFFICIENT_DATA",
                message="Please tell me the amount, e.g.: spent 50 on lunch",
            )

        user_id = row["user_id"]
        _category_map = {
            "food": "food",
            "transportation": "transportation", "transport": "transportation",
            "healthcare": "healthcare", "medical": "healthcare",
            "shopping": "shopping",
            "entertainment": "entertainment",
            "utilities": "utilities",
            "other": "other",
        }
        category_val = _category_map.get(req.entities.get("category", ""), "other")
        _date_kw = req.entities.get("date", "today")
        today = date.today()
        if _date_kw == "yesterday":
            purchase_date = (today - timedelta(days=1)).isoformat()
        elif _date_kw == "tomorrow":
            purchase_date = (today + timedelta(days=1)).isoformat()
        else:
            purchase_date = today.isoformat()

        try:
            with db.get_connection() as conn:
                file_hash = f"alf_{_uuid.uuid4().hex}"
                conn.execute(
                    "INSERT INTO upload_files "
                    "    (family_id, user_id, filename, content_hash, file_size, mime_type, storage_path) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (family_id, user_id, "hippo_quick_entry", file_hash,
                     0, "text/plain", "virtual://hippo"),
                )
                upload_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                currency = req.entities.get("currency") or _DEFAULT_CURRENCY
                conn.execute(
                    "INSERT INTO receipts "
                    "    (family_id, user_id, upload_file_id, merchant_name, merchant_normalized, "
                    "     purchase_date, total_amount, currency, category, status, confidence_score) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (family_id, user_id, upload_id, f"Hippo · {who}", "hippo_quick_entry",
                     purchase_date, float(amount), currency, category_val, "confirmed", 1.0),
                )
                receipt_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.execute(
                    "INSERT INTO receipt_deductions "
                    "    (receipt_id, is_deductible, deduction_type, evidence_text, evidence_level, amount) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (receipt_id, False, "none", "", "none", 0.0),
                )
                conn.execute(
                    "INSERT INTO audit_logs (user_id, action, entity_type, entity_id, details) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (user_id, "create", "receipt", receipt_id,
                     f"Hippo · {who}: {amount:.2f}"),
                )
            merchant_name = f"Hippo · {who}"
            return HippoExecuteResponse(
                request_id=req.request_id, status="success",
                message=f"Expense recorded: {_fmt_amount(float(amount), currency)} ({purchase_date}, {category_val})",
                data={
                    "expense_id": str(receipt_id),
                    "merchant_name": merchant_name,
                    "amount": float(amount),
                    "category": category_val,
                },
            )
        except Exception:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="SERVICE_ERROR", message="Failed to save, please try again.",
            )

    if req.intent == "add_income":
        amount = _entity_amount(req.entities.get("amount"))
        if not amount:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INSUFFICIENT_DATA",
                message="Please tell me the income amount, e.g.: received salary 5000",
            )

        user_id = row["user_id"]
        _income_category_map = {
            "food": "other", "transport": "other",
            "medical": "other", "shopping": "other",
        }
        # Simple income category: salary if no specific category extracted
        income_category = req.entities.get("category", "salary")
        if income_category not in ("salary", "bonus", "other"):
            income_category = "other"
        _date_kw = req.entities.get("date", "today")
        today = date.today()
        if _date_kw == "yesterday":
            income_date = (today - timedelta(days=1)).isoformat()
        elif _date_kw == "tomorrow":
            income_date = (today + timedelta(days=1)).isoformat()
        else:
            income_date = today.isoformat()

        try:
            with db.get_connection() as conn:
                currency = req.entities.get("currency") or _DEFAULT_CURRENCY
                conn.execute(
                    "INSERT INTO income_entries "
                    "    (family_id, user_id, amount, currency, category, source, income_date, notes) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (family_id, user_id, float(amount), currency, income_category,
                     req.source, income_date, "Hippo quick entry"),
                )
                entry_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
                conn.execute(
                    "INSERT INTO audit_logs (user_id, action, entity_type, entity_id, details) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (user_id, "create", "income_entry", entry_id,
                     f"Hippo quick income: {_fmt_amount(float(amount), currency)}"),
                )
            return HippoExecuteResponse(
                request_id=req.request_id, status="success",
                message=f"Income recorded: {_fmt_amount(float(amount), currency)} ({income_date}, {income_category})",
            )
        except Exception:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="SERVICE_ERROR", message="Failed to save, please try again.",
            )

    if req.intent == "set_budget":
        amount = _entity_amount(req.entities.get("amount"))
        if not amount:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INSUFFICIENT_DATA",
                message="Please tell me the budget amount, e.g.: set food budget 1000",
            )
        user_id = row["user_id"]
        category = req.entities.get("category", "overall")
        try:
            with db.get_connection() as conn:
                conn.execute(
                    "INSERT INTO budgets (family_id, user_id, category, period, amount, currency, updated_at) "
                    "VALUES (?, ?, ?, 'monthly', ?, 'CNY', datetime('now')) "
                    "ON CONFLICT(family_id, category, period) "
                    "DO UPDATE SET amount=excluded.amount, updated_at=excluded.updated_at",
                    (family_id, user_id, category, float(amount)),
                )
            return HippoExecuteResponse(
                request_id=req.request_id, status="success",
                message=f"Budget set: {category} ¥{float(amount):.2f}/month",
            )
        except Exception:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="SERVICE_ERROR", message="Failed to save budget, please try again.",
            )

    if req.intent == "process_receipt_image":
        import base64
        image_b64 = req.entities.get("image_data")
        mime_type = req.entities.get("mime_type", "image/jpeg")
        filename = req.entities.get("filename", "receipt.jpg")
        if not image_b64:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INSUFFICIENT_DATA", message="No image data provided.",
            )
        try:
            image_bytes = base64.b64decode(image_b64)
        except Exception:
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="INVALID_VALUE", message="Image data could not be decoded.",
            )

        user_id = row["user_id"]
        from shared import local_ai
        if await local_ai.amode("vision") == "local" and await local_ai.earshot_busy():
            # Earshot is in use: the photo waits in the queue and is read when Earshot is done.
            from services import receipt_queue
            queued = receipt_queue.enqueue(db, file_storage, family_id, user_id, filename, image_bytes, mime_type)
            if queued["status"] == "duplicate":
                return HippoExecuteResponse(request_id=req.request_id, status="success",
                                            message="This receipt photo was already uploaded.")
            return HippoExecuteResponse(
                request_id=req.request_id, status="success",
                message="Got the receipt. Earshot is in use, so I will read it when Earshot is done — "
                        "you can review it in the web app afterwards.",
            )
        svc = ReceiptIngestionService(db, file_storage)
        try:
            upload_status, receipt_id, extra = await svc.process_receipt_upload(
                family_id=family_id,
                user_id=user_id,
                file_content=image_bytes,
                filename=filename,
                mime_type=mime_type,
            )
        except Exception as exc:
            logger.error("Receipt image processing failed: %s", exc)
            return HippoExecuteResponse(
                request_id=req.request_id, status="error",
                error_code="SERVICE_ERROR",
                message="Receipt processing failed. Please try uploading via the web app.",
            )

        if upload_status == "duplicate":
            return HippoExecuteResponse(
                request_id=req.request_id, status="success",
                message="This receipt looks like a duplicate — it may already be recorded.",
            )

        # Build a human-readable confirmation from the extracted data
        extraction = (extra or {}).get("extraction") or {}
        merchant = extraction.get("merchant_name") or extraction.get("merchant_normalized") or "Unknown merchant"
        amount = extraction.get("total_amount")
        category = extraction.get("category", "")
        if amount:
            msg_text = f"Receipt recorded: {merchant} {_fmt_amount(float(amount), extraction.get('currency') or 'USD')}"
            if category:
                msg_text += f" ({category})"
            unsure = {"store": "store", "total": "total", "date": "date"}
            doubts = [unsure[d] for d in extraction.get("doubts") or [] if d in unsure]
            if doubts:
                msg_text += f"\nNot sure about the {', '.join(doubts)}. Please check it in the web app."
        else:
            msg_text = f"Receipt received from {merchant}. Please review in the web app to confirm details."

        return HippoExecuteResponse(
            request_id=req.request_id, status="success",
            message=msg_text,
            data={
                "expense_id": str(receipt_id) if receipt_id is not None else None,
                "merchant_name": merchant,
                "amount": float(amount) if amount else None,
                "category": category,
                "currency": extraction.get("currency"),
            },
        )

    return HippoExecuteResponse(
        request_id=req.request_id, status="error",
        error_code="NOT_FOUND", message="Unknown intent",
    )
