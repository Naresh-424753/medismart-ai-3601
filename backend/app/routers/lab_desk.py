"""Laboratory desk: test requests from doctors, barcoded sample tracking, result entry with reference ranges, four-eyes approval before anything reaches
the patient, critical-value alerts, billing, the test / rate list and reagent stock.

Safety rules built in:
* a sample cannot be started or resulted without scanning / typing its own barcode (prevents sample mix-ups);
* results stay private to the lab until an approver releases them; the patient never sees an unverified report;
* the person who entered a result cannot approve it, unless they are the only authorised approver in the system (then it is flagged self_approved);
* critical values alert the ordering doctor immediately, even before approval (patient safety beats paperwork).
"""
import os
import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from .. import crypto
from ..services import blobstore
from ..access import can_access
from ..common import audit, log_event, new_id, notify, now, today
from ..config import settings
from ..db import get_db
from ..deps import current_user, require_roles
from ..services import report_analyzer as ra
from .labs import TEST_FIELDS, get_catalog, snapshot

router = APIRouter(prefix="/lab", tags=["lab desk"])
lab_only = require_roles("lab")
doctor_only = require_roles("doctor")
admin_only = require_roles("admin", "super_admin")
approver_roles = require_roles("lab", "doctor")

ACTIVE = ("booked", "recollect", "sample_collected", "processing", "awaiting_approval")
ATTACH_EXT = {".pdf", ".png", ".jpg", ".jpeg"}
PRIORITIES = ("routine", "urgent")


# ---------------- helpers ----------------
def _age_sex_row(b: dict) -> dict:
    return {"patient_name": b.get("patient_name"), "patient_health_id": b.get("patient_health_id"), "patient_age": b.get("patient_age"), "patient_sex": b.get("patient_sex")}


async def _booking(db, bid: str) -> dict:
    b = await db.lab_bookings.find_one({"id": bid})
    if not b:
        raise HTTPException(404, "Request not found")
    return b


def _row(b: dict) -> dict:
    out = {k: v for k, v in b.items() if k != "_id"}
    out["priority"] = b.get("priority", "routine")
    out["payment"] = b.get("payment") or {"status": "pending"}
    return out


def _sort_key(b: dict):
    urgent = b.get("priority") == "urgent" or b.get("has_critical")
    return (0 if urgent else 1, b.get("created_at", ""))


def _norm(code: str) -> str:
    return re.sub(r"\s+", "", code or "").upper()


async def _new_barcode(db) -> str:
    for _ in range(20):
        code = "LB" + "".join(c for c in new_id().upper() if c.isalnum())[:8]
        if not await db.lab_bookings.find_one({"barcode": code}):
            return code
    raise HTTPException(500, "Could not allocate a barcode")


async def _lab_users(db) -> list[dict]:
    return await db.users.find({"role": "lab", "status": {"$ne": "suspended"}}, {"_id": 0}).to_list(100)


async def _approvers(db) -> list[dict]:
    labs = [u for u in await _lab_users(db) if u.get("can_approve", True)]
    docs = await db.users.find({"role": "doctor", "lab_approver": True, "status": {"$ne": "suspended"}}, {"_id": 0}).to_list(100)
    return labs + docs


def fields_for(b: dict, cat: dict, sex: str | None) -> list[dict]:
    """Result-entry form: each measured value with unit and normal range (Hb range follows the patient's sex)."""
    keys: list[str] = []
    for t in b["tests"]:
        ks = (cat.get(t["id"]) or {}).get("fields") or TEST_FIELDS.get(t["id"], [])
        keys += [k for k in ks if k not in keys]
    out = []
    for k in keys:
        r = ra.REFS.get(k)
        if not r:
            continue
        low, high = r["low"], r["high"]
        if k == "hemoglobin" and sex:
            low, high = (13.0, 17.5) if str(sex).lower().startswith("m") else (12.0, 15.5)
        out.append({"key": k, "name": r["name"], "unit": r["unit"], "low": low, "high": high})
    return out


# ---------------- requests from doctors ----------------
async def create_request(db, doctor: dict, patient_user_id: str, test_ids: list[str], priority: str = "routine", note: str = "") -> dict:
    """Used by the prescription form and by POST /lab/requests. The doctor must be treating the patient (booked + consent)."""
    if priority not in PRIORITIES:
        raise HTTPException(400, f"priority must be one of {PRIORITIES}")
    if not await can_access(db, doctor, patient_user_id, "summary"):
        raise HTTPException(403, "You can only request tests for your own patients")
    cat = {t["id"]: t for t in await get_catalog(db)}
    if not test_ids or any(t not in cat for t in test_ids):
        raise HTTPException(400, "Unknown or inactive test id")
    pu = await db.users.find_one({"id": patient_user_id})
    tests = [{"id": t, "name": cat[t]["name"], "price": cat[t]["price"]} for t in dict.fromkeys(test_ids)]
    doc = {"id": new_id(), "user_id": patient_user_id, "patient_name": pu["name"], "tests": tests, "home_collection": False, "address": "", "slot": "",
           "total": sum(t["price"] for t in tests), "status": "booked", "verified": False, "report_id": None, "created_at": now(), "source": "doctor", "priority": priority,
           "ordered_by": {"user_id": doctor["id"], "name": doctor["name"]}, "clinical_note": note[:300], "payment": {"status": "pending"}, **await snapshot(db, pu)}
    await db.lab_bookings.insert_one(dict(doc))
    await notify(db, pu, "Lab tests requested", f"Dr. {doctor['name']} asked for: {', '.join(t['name'] for t in tests)}. Visit the lab or book a home collection.", "lab", ("app",))
    if priority == "urgent":
        for u in await _lab_users(db):
            await notify(db, u, "URGENT test request", f"{pu['name']}: {', '.join(t['name'] for t in tests)} (Dr. {doctor['name']})", "lab", ("app",))
    await audit(db, doctor["id"], "lab_request", f"{doc['id'][:8]}|{priority}", role=doctor["role"])
    doc.pop("_id", None)
    return doc


class RequestIn(BaseModel):
    patient_user_id: str
    test_ids: list[str] = Field(min_length=1, max_length=20)
    priority: str = "routine"
    note: str = Field(default="", max_length=300)


@router.post("/requests", status_code=201)
async def doctor_request(body: RequestIn, user: dict = Depends(doctor_only)):
    return await create_request(get_db(), user, body.patient_user_id, body.test_ids, body.priority, body.note)


# ---------------- dashboard ----------------
@router.get("/dashboard")
async def dashboard(user: dict = Depends(lab_only)):
    db = get_db()
    bs = await db.lab_bookings.find({}, {"_id": 0}).to_list(5000)
    t = today()
    todays = [b for b in bs if b["created_at"][:10] == t]
    active = [b for b in bs if b["status"] in ACTIVE]
    urgent = sorted([b for b in active if b.get("priority") == "urgent" or b.get("has_critical")], key=_sort_key)[:10]
    stock = await _stock_view(db)
    return {"today_requests": len(todays), "today_tests": sum(len(b["tests"]) for b in todays), "pending": len(active),
            "completed_today": sum(1 for b in bs if b["status"] == "completed" and (b.get("completed_at") or "")[:10] == t),
            "awaiting_approval": sum(1 for b in bs if b["status"] == "awaiting_approval"), "recollect": sum(1 for b in bs if b["status"] == "recollect"),
            "by_status": {s: sum(1 for b in bs if b["status"] == s) for s in (*ACTIVE, "completed")},
            "urgent": [_row(b) for b in urgent],
            "stock_alerts": {"low": len(stock["low"]), "expiring": len(stock["expiring"]), "expired": len(stock["expired"])},
            "pending_amount": round(sum(b["total"] for b in bs if (b.get("payment") or {}).get("status") != "paid" and b["status"] != "cancelled"), 2)}


@router.get("/requests")
async def list_requests(status: str | None = None, priority: str | None = None, q: str | None = None, user: dict = Depends(lab_only)):
    db = get_db()
    query: dict = {}
    if status == "active":
        query["status"] = {"$in": list(ACTIVE)}
    elif status:
        query["status"] = status
    if priority:
        query["priority"] = priority
    rows = await db.lab_bookings.find(query, {"_id": 0}).to_list(1000)
    if q:
        ql = q.lower()
        rows = [b for b in rows if ql in (b.get("patient_name") or "").lower() or ql in (b.get("barcode") or "").lower() or ql in (b.get("patient_health_id") or "").lower()]
    return [_row(b) for b in sorted(rows, key=_sort_key)[:300]]


@router.get("/requests/{bid}")
async def request_detail(bid: str, user: dict = Depends(approver_roles)):
    db = get_db()
    b = await _booking(db, bid)
    if user["role"] == "doctor" and not user.get("lab_approver"):
        raise HTTPException(403, "Not an authorised approver")
    cat = {t["id"]: t for t in await get_catalog(db, active_only=False)}
    out = _row(b)
    out["form"] = fields_for(b, cat, b.get("patient_sex"))
    if b.get("result_id"):
        out["result"] = await db.lab_results.find_one({"id": b["result_id"]}, {"_id": 0})
    out["attachments"] = await db.lab_attachments.find({"booking_id": bid}, {"_id": 0}).to_list(20)
    return out


# ---------------- sample tracking ----------------
@router.post("/requests/{bid}/collect")
async def collect(bid: str, user: dict = Depends(lab_only)):
    """Sample taken: allocates the barcode that must travel with the tube (also used again after a re-collection)."""
    db = get_db()
    b = await _booking(db, bid)
    if b["status"] not in ("booked", "recollect"):
        raise HTTPException(409, f"Sample cannot be collected when the request is '{b['status']}'")
    code = await _new_barcode(db)
    n = b.get("recollect_count", 0) + (1 if b["status"] == "recollect" else 0)
    hist = (b.get("sample_history") or []) + [{"event": "collected", "barcode": code, "by": user["name"], "ts": now()}]
    await db.lab_bookings.update_one({"id": bid}, {"$set": {"status": "sample_collected", "barcode": code, "collected_at": now(), "collected_by": user["name"], "recollect_count": n, "sample_history": hist}})
    await notify(db, await db.users.find_one({"id": b["user_id"]}), "Sample collected", "Your lab sample was collected. We will tell you when the report is ready.", "lab")
    return {"id": bid, "status": "sample_collected", "barcode": code}


class RejectIn(BaseModel):
    reason: str = Field(min_length=3, max_length=200)


@router.post("/requests/{bid}/reject-sample")
async def reject_sample(bid: str, body: RejectIn, user: dict = Depends(lab_only)):
    """Haemolysed, clotted, wrong tube, insufficient quantity: the sample is discarded and the patient is asked to give a fresh one."""
    db = get_db()
    b = await _booking(db, bid)
    if b["status"] not in ("sample_collected", "processing"):
        raise HTTPException(409, "Only a collected sample can be rejected")
    hist = (b.get("sample_history") or []) + [{"event": "rejected", "barcode": b.get("barcode"), "reason": body.reason, "by": user["name"], "ts": now()}]
    await db.lab_bookings.update_one({"id": bid}, {"$set": {"status": "recollect", "reject_reason": body.reason, "sample_history": hist}, "$unset": {"barcode": ""}})
    msg = f"Your sample could not be used ({body.reason}). Please give a fresh sample; there is no extra charge."
    await notify(db, await db.users.find_one({"id": b["user_id"]}), "Fresh sample needed", msg, "lab", ("app", "sms"))
    if b.get("ordered_by"):
        await notify(db, await db.users.find_one({"id": b["ordered_by"]["user_id"]}), "Lab: sample re-collection", f"{b['patient_name']}: {body.reason}", "lab")
    return {"id": bid, "status": "recollect"}


class ScanIn(BaseModel):
    barcode: str = Field(min_length=4, max_length=30)


def _check_barcode(b: dict, code: str):
    if not b.get("barcode") or _norm(code) != _norm(b["barcode"]):
        raise HTTPException(409, "Barcode does not match this request. Check the tube label: this may be another patient's sample.")


@router.post("/requests/{bid}/start")
async def start_testing(bid: str, body: ScanIn, user: dict = Depends(lab_only)):
    db = get_db()
    b = await _booking(db, bid)
    if b["status"] != "sample_collected":
        raise HTTPException(409, f"Cannot start testing when the request is '{b['status']}'")
    _check_barcode(b, body.barcode)
    await db.lab_bookings.update_one({"id": bid}, {"$set": {"status": "processing", "processing_at": now()}})
    return {"id": bid, "status": "processing"}


# ---------------- results ----------------
class ResultIn(BaseModel):
    barcode: str = Field(min_length=4, max_length=30)
    values: dict[str, float] = Field(default_factory=dict)
    text: str = Field(default="", max_length=3000)
    notes: str = Field(default="", max_length=500)


@router.post("/requests/{bid}/result")
async def enter_result(bid: str, body: ResultIn, user: dict = Depends(lab_only)):
    db = get_db()
    b = await _booking(db, bid)
    if b["status"] not in ("sample_collected", "processing"):
        raise HTTPException(409, f"Results cannot be entered when the request is '{b['status']}'")
    _check_barcode(b, body.barcode)
    values = {k: v for k, v in body.values.items() if k in ra.REFS}
    if body.text.strip():
        values = {**ra.extract_values(body.text), **values}
    if not values:
        raise HTTPException(422, "Enter at least one result value")
    for k, v in values.items():
        if v < 0 or v > 10_000_000:
            raise HTTPException(422, f"Value for {k} is out of range")
    res = ra.analyze(values, b.get("patient_sex"))
    critical = [f for f in res["findings"] if f["status"] != "normal" and f["severity"] == "critical"]
    rid = new_id()
    doc = {"id": rid, "booking_id": bid, "barcode": b["barcode"], "values": values, "findings": res["findings"], "summary": res["summary"], "abnormal_count": res["abnormal_count"],
           "critical": [{"test": f["test"], "value": f["value"], "unit": f["unit"], "status": f["status"]} for f in critical], "notes": body.notes,
           "status": "pending_approval", "entered_by": user["id"], "entered_by_name": user["name"], "entered_at": now()}
    await db.lab_results.insert_one(dict(doc))
    await db.lab_bookings.update_one({"id": bid}, {"$set": {"status": "awaiting_approval", "result_id": rid, "has_critical": bool(critical), "result_entered_at": now()}})
    if critical:
        txt = "; ".join(f"{c['test']} {c['value']} {c['unit']} ({c['status']})" for c in doc["critical"])
        if b.get("ordered_by"):
            await notify(db, await db.users.find_one({"id": b["ordered_by"]["user_id"]}), "CRITICAL lab value (awaiting verification)", f"{b['patient_name']}: {txt}. Please act now; the formal report follows after approval.", "lab", ("app", "sms"))
        for a in await _approvers(db):
            if a["id"] != user["id"]:
                await notify(db, a, "CRITICAL value to verify", f"{b['patient_name']}: {txt}", "lab", ("app",))
        await audit(db, user["id"], "lab_critical_value", f"{bid[:8]}|{len(critical)}", role=user["role"])
    doc.pop("_id", None)
    return {"result_id": rid, "summary": res["summary"], "critical": doc["critical"], "status": "awaiting_approval"}


@router.post("/requests/{bid}/attachment", status_code=201)
async def attach_machine_report(bid: str, file: UploadFile = File(...), user: dict = Depends(lab_only)):
    db = get_db()
    b = await _booking(db, bid)
    if b["status"] == "completed":
        raise HTTPException(409, "This request is already released")
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ATTACH_EXT:
        raise HTTPException(400, f"Allowed file types: {sorted(ATTACH_EXT)}")
    data = await file.read()
    if len(data) > settings.MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(413, f"File too large (max {settings.MAX_UPLOAD_MB} MB)")
    return await save_attachment(db, b, user, file.filename or "report" + ext, ext, data, file.content_type)


async def save_attachment(db, b: dict, user: dict, filename: str, ext: str, data: bytes, content_type: str | None = None) -> dict:
    aid = new_id()
    blobstore.put(user["id"], aid, crypto.encrypt(data))
    doc = {"id": aid, "booking_id": b["id"], "owner_user_id": user["id"], "filename": re.sub(r"[^\w.\- ]", "_", filename)[:80], "ext": ext, "size": len(data),
           "content_type": content_type or "application/octet-stream", "uploaded_by": user["name"], "ts": now()}
    await db.lab_attachments.insert_one(dict(doc))
    doc.pop("_id", None)
    return doc


# ---------------- approval ----------------
class ApproveIn(BaseModel):
    remarks: str = Field(default="", max_length=300)


async def _may_approve(db, user: dict) -> bool:
    if user["role"] == "lab":
        return user.get("can_approve", True) is not False
    return user["role"] == "doctor" and bool(user.get("lab_approver"))


@router.post("/requests/{bid}/approve")
async def approve(bid: str, body: ApproveIn, user: dict = Depends(approver_roles)):
    """Release the report to the doctor and the patient. Needs an authorised approver; the person who entered the result cannot approve it
    (unless they are the only approver in the system, which is recorded as self_approved)."""
    db = get_db()
    if not await _may_approve(db, user):
        raise HTTPException(403, "Only the pathologist / an authorised approver can release reports")
    b = await _booking(db, bid)
    if b["status"] != "awaiting_approval" or not b.get("result_id"):
        raise HTTPException(409, "No result is waiting for approval")
    res = await db.lab_results.find_one({"id": b["result_id"]})
    self_approved = False
    if res["entered_by"] == user["id"]:
        if len(await _approvers(db)) > 1:
            raise HTTPException(403, "Another authorised person must approve a result you entered (second check).")
        self_approved = True
    rep_id = new_id()
    title = "Lab: " + ", ".join(t["name"] for t in b["tests"])
    await db.reports.insert_one({"id": rep_id, "user_id": b["user_id"], "title": title, "report_date": today(), "source": "lab", "lab_verified": True, "verified_by": user["name"],
                                 "categories": ra.detect_categories(res["values"]), "values": res["values"], "findings": res["findings"], "summary": res["summary"],
                                 "abnormal_count": res["abnormal_count"], "comparison": [], "ts": now()})
    # machine / PDF reports go into the patient's own documents (encrypted) so they can open and share them like any other document
    for a in await db.lab_attachments.find({"booking_id": bid}, {"_id": 0}).to_list(20):
        raw = blobstore.get(a["owner_user_id"], a["id"])
        if raw is None:
            continue
        did = new_id()
        blobstore.put(b["user_id"], did, raw)
        await db.documents.insert_one({"id": did, "user_id": b["user_id"], "title": f"Lab report ({a['filename']})", "category": "lab", "filename": a["filename"], "ext": a["ext"],
                                       "size": a["size"], "content_type": a["content_type"], "created_at": now()})
    upd = {"status": "completed", "verified": True, "verified_by": user["name"], "verified_at": now(), "completed_at": now(), "report_id": rep_id, "self_approved": self_approved, "approve_remarks": body.remarks}
    await db.lab_bookings.update_one({"id": bid}, {"$set": upd})
    await db.lab_results.update_one({"id": res["id"]}, {"$set": {"status": "approved", "approved_by": user["name"], "approved_at": now()}})
    pu = await db.users.find_one({"id": b["user_id"]})
    if res["critical"]:
        await notify(db, pu, "Lab report ready: please see a doctor", f"{res['summary']} Some values need prompt medical attention. Contact your doctor today.", "lab", ("app", "email", "sms"))
    else:
        await notify(db, pu, "Lab report ready", f"Your report is ready. {res['summary']}", "lab", ("app", "email", "sms"))
    if b.get("ordered_by"):
        await notify(db, await db.users.find_one({"id": b["ordered_by"]["user_id"]}), "Lab report released", f"{b['patient_name']}: {title}. {res['summary']}", "lab", ("app", "email"))
    await audit(db, user["id"], "lab_report_release", f"{bid[:8]}|self={self_approved}", role=user["role"])
    await log_event(db, b["user_id"], "lab", f"Lab report released: {title}")
    return {"released": True, "report_id": rep_id, "self_approved": self_approved}


class ReturnIn(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@router.post("/requests/{bid}/return")
async def return_for_correction(bid: str, body: ReturnIn, user: dict = Depends(approver_roles)):
    db = get_db()
    if not await _may_approve(db, user):
        raise HTTPException(403, "Only an authorised approver can send a result back")
    b = await _booking(db, bid)
    if b["status"] != "awaiting_approval":
        raise HTTPException(409, "No result is waiting for approval")
    await db.lab_results.update_one({"id": b["result_id"]}, {"$set": {"status": "returned", "returned_by": user["name"], "return_reason": body.reason}})
    await db.lab_bookings.update_one({"id": bid}, {"$set": {"status": "processing", "has_critical": False, "return_reason": body.reason}, "$unset": {"result_id": ""}})
    return {"id": bid, "status": "processing"}


@router.patch("/approvers/{user_id}")
async def set_approver(user_id: str, approver: bool, user: dict = Depends(admin_only)):
    """Admin decides who is the pathologist / authorised doctor. Lab staff default to approver unless switched off."""
    db = get_db()
    u = await db.users.find_one({"id": user_id})
    if not u or u["role"] not in ("lab", "doctor"):
        raise HTTPException(404, "Lab or doctor account not found")
    field = "can_approve" if u["role"] == "lab" else "lab_approver"
    await db.users.update_one({"id": user_id}, {"$set": {field: approver}})
    await audit(db, user["id"], "lab_approver_set", f"{user_id}|{approver}", role=user["role"])
    return {"user_id": user_id, field: approver}


@router.get("/attachments/{aid}")
async def download_attachment(aid: str, user: dict = Depends(current_user)):
    from fastapi.responses import Response
    db = get_db()
    a = await db.lab_attachments.find_one({"id": aid}, {"_id": 0})
    if not a or user["role"] not in ("lab", "admin", "super_admin"):
        raise HTTPException(404, "File not found")  # patients and doctors get the released copy through Documents
    raw = blobstore.get(a["owner_user_id"], aid)
    if raw is None:
        raise HTTPException(404, "File missing")
    return Response(crypto.decrypt(raw), media_type=a["content_type"], headers={"Content-Disposition": f'attachment; filename="{a["filename"]}"'})


# ---------------- billing ----------------
class PayIn(BaseModel):
    status: str = "paid"
    method: str = "cash"  # cash | upi | card


@router.get("/billing")
async def billing(status: str | None = None, user: dict = Depends(lab_only)):
    db = get_db()
    bs = await db.lab_bookings.find({}, {"_id": 0}).to_list(5000)
    rows = []
    for b in sorted(bs, key=lambda b: b["created_at"], reverse=True):
        pay = b.get("payment") or {"status": "pending"}
        if status and pay["status"] != status:
            continue
        rows.append({"id": b["id"], "patient_name": b["patient_name"], "date": b["created_at"][:10], "tests": b["tests"], "home_collection": b.get("home_collection", False),
                     "total": b["total"], "payment": pay, "status": b["status"]})
    paid = [b for b in bs if (b.get("payment") or {}).get("status") == "paid"]
    return {"rows": rows[:300], "pending_amount": round(sum(b["total"] for b in bs if (b.get("payment") or {}).get("status") != "paid"), 2),
            "collected_today": round(sum(b["total"] for b in paid if (b["payment"].get("paid_at") or "")[:10] == today()), 2), "home_collection_fee": 100}


@router.post("/requests/{bid}/payment")
async def set_payment(bid: str, body: PayIn, user: dict = Depends(lab_only)):
    if body.status not in ("paid", "pending") or body.method not in ("cash", "upi", "card"):
        raise HTTPException(400, "status must be paid or pending; method cash, upi or card")
    db = get_db()
    b = await _booking(db, bid)
    pay = {"status": body.status, "method": body.method, "amount": b["total"], "paid_at": now() if body.status == "paid" else None, "received_by": user["name"]} if body.status == "paid" else {"status": "pending"}
    await db.lab_bookings.update_one({"id": bid}, {"$set": {"payment": pay}})
    await audit(db, user["id"], "lab_payment", f"{bid[:8]}|{body.status}|{b['total']}", role=user["role"])
    return {"id": bid, "payment": pay}


# ---------------- test list and rates ----------------
class TestIn(BaseModel):
    name: str = Field(min_length=2, max_length=90)
    price: float = Field(ge=0, le=100000)
    type: str = "blood"
    sample_type: str = Field(default="Blood", max_length=40)
    tat_hours: int = Field(default=24, ge=1, le=720)
    fields: list[str] = Field(default_factory=list, max_length=40)


class TestPatch(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=90)
    price: float | None = Field(default=None, ge=0, le=100000)
    sample_type: str | None = Field(default=None, max_length=40)
    tat_hours: int | None = Field(default=None, ge=1, le=720)
    active: bool | None = None
    fields: list[str] | None = Field(default=None, max_length=40)


@router.get("/tests")
async def tests(user: dict = Depends(lab_only)):
    return await get_catalog(get_db(), active_only=False)


@router.post("/tests", status_code=201)
async def add_test(body: TestIn, user: dict = Depends(lab_only)):
    db = get_db()
    await get_catalog(db)
    if body.type not in ("blood", "urine", "package", "other"):
        raise HTTPException(400, "type must be blood, urine, package or other")
    bad = [f for f in body.fields if f not in ra.REFS]
    if bad:
        raise HTTPException(400, f"Unknown result fields: {bad}. Valid: {sorted(ra.REFS)}")
    tid = re.sub(r"[^a-z0-9]+", "_", body.name.lower()).strip("_")[:30] or new_id()[:8]
    if await db.lab_tests.find_one({"id": tid}):
        raise HTTPException(409, "A test with this name already exists")
    doc = {"id": tid, "name": body.name, "price": body.price, "type": body.type, "sample_type": body.sample_type, "tat_hours": body.tat_hours, "active": True, "fields": body.fields}
    await db.lab_tests.insert_one(dict(doc))
    await audit(db, user["id"], "lab_test_add", f"{tid}|{body.price}", role=user["role"])
    return doc


@router.patch("/tests/{tid}")
async def edit_test(tid: str, body: TestPatch, user: dict = Depends(lab_only)):
    db = get_db()
    t = await db.lab_tests.find_one({"id": tid})
    if not t:
        raise HTTPException(404, "Test not found")
    upd = body.model_dump(exclude_none=True)
    if "fields" in upd and any(f not in ra.REFS for f in upd["fields"]):
        raise HTTPException(400, "Unknown result field")
    if upd:
        await db.lab_tests.update_one({"id": tid}, {"$set": upd})
        if "price" in upd and upd["price"] != t["price"]:
            await audit(db, user["id"], "lab_rate_change", f"{tid}|{t['price']}->{upd['price']}", role=user["role"])  # old bookings keep the price they were booked at
    return {**{k: v for k, v in t.items() if k != "_id"}, **upd}


# ---------------- reagent / kit stock ----------------
class StockIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    kind: str = "kit"  # kit | chemical | consumable
    lot_no: str = Field(default="", max_length=40)
    quantity: float = Field(ge=0, le=1_000_000)
    unit: str = Field(default="pcs", max_length=12)
    min_qty: float = Field(default=0, ge=0)
    expiry: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class StockPatch(BaseModel):
    quantity: float | None = Field(default=None, ge=0)
    delta: float | None = None  # +50 received, -2 used
    min_qty: float | None = Field(default=None, ge=0)
    expiry: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    lot_no: str | None = Field(default=None, max_length=40)


def _flags(i: dict, soon: str, t: str) -> dict:
    exp = i.get("expiry")
    return {**{k: v for k, v in i.items() if k != "_id"}, "expired": bool(exp and exp < t), "expiring": bool(exp and t <= exp <= soon), "low": i["quantity"] <= i.get("min_qty", 0)}


async def _stock_view(db) -> dict:
    t = today()
    soon = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
    items = [_flags(i, soon, t) for i in await db.lab_stock.find({}, {"_id": 0}).sort("name", 1).to_list(2000)]
    return {"items": items, "low": [i for i in items if i["low"] and not i["expired"]], "expiring": [i for i in items if i["expiring"]], "expired": [i for i in items if i["expired"]]}


@router.get("/stock")
async def stock(user: dict = Depends(lab_only)):
    return await _stock_view(get_db())


@router.post("/stock", status_code=201)
async def add_stock(body: StockIn, user: dict = Depends(lab_only)):
    if body.kind not in ("kit", "chemical", "consumable"):
        raise HTTPException(400, "kind must be kit, chemical or consumable")
    db = get_db()
    doc = {"id": new_id(), **body.model_dump(), "updated_by": user["name"], "updated_at": now()}
    await db.lab_stock.insert_one(dict(doc))
    doc.pop("_id", None)
    return doc


@router.patch("/stock/{sid}")
async def edit_stock(sid: str, body: StockPatch, user: dict = Depends(lab_only)):
    db = get_db()
    i = await db.lab_stock.find_one({"id": sid})
    if not i:
        raise HTTPException(404, "Stock item not found")
    upd = {k: v for k, v in body.model_dump(exclude_none=True).items() if k != "delta"}
    if body.delta is not None:
        upd["quantity"] = max(0, round(i["quantity"] + body.delta, 3))
    if body.delta is not None and body.delta < 0 and i.get("expiry") and i["expiry"] < today():
        raise HTTPException(409, "This lot is expired. Do not use it; remove it instead.")
    upd.update(updated_by=user["name"], updated_at=now())
    await db.lab_stock.update_one({"id": sid}, {"$set": upd})
    return {**{k: v for k, v in i.items() if k != "_id"}, **upd}


@router.delete("/stock/{sid}")
async def delete_stock(sid: str, user: dict = Depends(lab_only)):
    await get_db().lab_stock.delete_one({"id": sid})
    return {"ok": True}