"""Insurance claims / cashless pre-authorisation: patient builds a claim (optionally from a hospital bill), attaches documents, submits and tracks it;
the hospital's insurance desk (or an admin) reviews it. No money moves here: this is the paperwork + status workflow."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..common import audit, new_id, notify, now
from ..db import get_db
from ..deps import current_user, require_roles

router = APIRouter(prefix="/claims", tags=["claims"])
patient_only = require_roles("patient")
staff_only = require_roles("hospital", "admin")  # super_admin passes automatically

TYPES = ("cashless_preauth", "reimbursement")
STAFF_FLOW = {  # current status -> statuses staff may move it to
    "submitted": {"under_review", "info_needed", "approved", "partially_approved", "rejected"},
    "under_review": {"info_needed", "approved", "partially_approved", "rejected"},
    "approved": {"settled"}, "partially_approved": {"settled"},
}
PATIENT_WITHDRAWABLE = {"draft", "submitted", "under_review", "info_needed"}


class ClaimIn(BaseModel):
    claim_type: str = "reimbursement"
    bill_id: str | None = None
    insurer: str = Field(default="", max_length=80)
    policy_no: str = Field(default="", max_length=40)
    amount_claimed: float | None = Field(default=None, gt=0, le=10_000_000)
    diagnosis: str = Field(default="", max_length=200)
    notes: str = Field(default="", max_length=500)


class DocIn(BaseModel):
    document_id: str


class StatusIn(BaseModel):
    status: str
    approved_amount: float | None = Field(default=None, ge=0)
    remarks: str = Field(default="", max_length=500)


class ReplyIn(BaseModel):
    message: str = Field(min_length=2, max_length=500)


def _view(c: dict) -> dict:
    return {k: v for k, v in c.items() if k != "_id"}


async def _own(db, cid, user):
    c = await db.claims.find_one({"id": cid, "user_id": user["id"]})
    if not c:
        raise HTTPException(404, "Claim not found")
    return c


async def _push(db, cid: str, status: str, who: str, note: str = "", extra: dict | None = None):
    await db.claims.update_one({"id": cid}, {"$set": {"status": status, "updated_at": now(), **(extra or {})}, "$push": {"history": {"status": status, "by": who, "note": note, "ts": now()}}})


@router.post("", status_code=201)
async def create_claim(body: ClaimIn, user: dict = Depends(patient_only)):
    db = get_db()
    if body.claim_type not in TYPES:
        raise HTTPException(400, f"claim_type must be one of {TYPES}")
    bill = None
    if body.bill_id:
        bill = await db.bills.find_one({"id": body.bill_id, "patient_user_id": user["id"]})
        if not bill:
            raise HTTPException(404, "Bill not found for your account")
        if await db.claims.find_one({"bill_id": body.bill_id, "status": {"$nin": ["withdrawn", "rejected"]}}):
            raise HTTPException(409, "There is already an active claim for this bill")
    amount = body.amount_claimed or (bill["total"] if bill else None)
    if not amount:
        raise HTTPException(400, "Enter the claim amount (or pick a bill)")
    if bill and amount > bill["total"]:
        raise HTTPException(400, f"Claim amount cannot exceed the bill total (Rs {bill['total']:.0f})")
    prof = (await db.patients.find_one({"user_id": user["id"]}) or {}).get("insurance") or {}
    doc = {"id": new_id(), "user_id": user["id"], "patient_name": user["name"], "claim_type": body.claim_type, "bill_id": body.bill_id, "hospital_id": bill["hospital_id"] if bill else None,
           "insurer": body.insurer or prof.get("provider", ""), "policy_no": body.policy_no or prof.get("policy_no", ""), "amount_claimed": round(float(amount), 2), "approved_amount": None,
           "diagnosis": body.diagnosis, "notes": body.notes, "documents": [], "status": "draft", "remarks": "", "created_at": now(), "updated_at": now(),
           "history": [{"status": "draft", "by": "patient", "note": "", "ts": now()}]}
    await db.claims.insert_one(dict(doc))
    await audit(db, user["id"], "claim_create", doc["id"][:8], role=user["role"])
    return _view(doc)


@router.get("")
async def my_claims(user: dict = Depends(patient_only)):
    return [_view(c) for c in await get_db().claims.find({"user_id": user["id"]}, {"_id": 0}).sort("created_at", -1).limit(100).to_list(100)]


@router.get("/summary")
async def summary(user: dict = Depends(patient_only)):
    rows = await get_db().claims.find({"user_id": user["id"]}, {"_id": 0}).to_list(500)
    pend = ("submitted", "under_review", "info_needed")
    return {"count": len(rows), "claimed": round(sum(c["amount_claimed"] for c in rows if c["status"] != "withdrawn"), 2),
            "approved": round(sum(c.get("approved_amount") or 0 for c in rows if c["status"] in ("approved", "partially_approved", "settled")), 2),
            "pending": sum(1 for c in rows if c["status"] in pend)}


@router.post("/{cid}/documents")
async def attach(cid: str, body: DocIn, user: dict = Depends(patient_only)):
    db = get_db()
    c = await _own(db, cid, user)
    if c["status"] not in ("draft", "info_needed"):
        raise HTTPException(409, "Documents can only be added to a draft claim or when the insurer asked for more information")
    d = await db.documents.find_one({"id": body.document_id, "user_id": user["id"]}, {"_id": 0})
    if not d:
        raise HTTPException(404, "Document not found in your records")
    if any(x["id"] == d["id"] for x in c["documents"]):
        raise HTTPException(409, "Already attached")
    if len(c["documents"]) >= 15:
        raise HTTPException(400, "A claim can have at most 15 documents")
    await db.claims.update_one({"id": cid}, {"$push": {"documents": {"id": d["id"], "title": d["title"], "e2ee": bool(d.get("e2ee"))}}, "$set": {"updated_at": now()}})
    return {"attached": d["id"]}


@router.delete("/{cid}/documents/{did}")
async def detach(cid: str, did: str, user: dict = Depends(patient_only)):
    db = get_db()
    c = await _own(db, cid, user)
    if c["status"] not in ("draft", "info_needed"):
        raise HTTPException(409, "This claim can no longer be edited")
    await db.claims.update_one({"id": cid}, {"$pull": {"documents": {"id": did}}})
    return {"removed": did}


@router.post("/{cid}/submit")
async def submit(cid: str, user: dict = Depends(patient_only)):
    db = get_db()
    c = await _own(db, cid, user)
    if c["status"] != "draft":
        raise HTTPException(409, "Only a draft claim can be submitted")
    missing = [n for n, v in (("insurer", c["insurer"]), ("policy number", c["policy_no"])) if not v]
    if missing:
        raise HTTPException(400, "Fill in: " + ", ".join(missing))
    if not c["documents"]:
        raise HTTPException(400, "Attach at least one document (bill, discharge summary, prescription...)")
    await _push(db, cid, "submitted", "patient")
    if c.get("hospital_id"):
        h = await db.hospitals.find_one({"id": c["hospital_id"]})
        if h:
            await notify(db, await db.users.find_one({"id": h["user_id"]}), "New insurance claim", f"{c['patient_name']} submitted a {c['claim_type'].replace('_', ' ')} claim of Rs {c['amount_claimed']:.0f}.", "claim", ("app",))
    await audit(db, user["id"], "claim_submit", cid[:8], role=user["role"])
    return {"id": cid, "status": "submitted"}


@router.post("/{cid}/reply")
async def reply(cid: str, body: ReplyIn, user: dict = Depends(patient_only)):
    """Answer an 'information needed' request; sends the claim back to review."""
    db = get_db()
    c = await _own(db, cid, user)
    if c["status"] != "info_needed":
        raise HTTPException(409, "The insurer has not asked for more information")
    await _push(db, cid, "under_review", "patient", body.message)
    return {"id": cid, "status": "under_review"}


@router.post("/{cid}/withdraw")
async def withdraw(cid: str, user: dict = Depends(patient_only)):
    db = get_db()
    c = await _own(db, cid, user)
    if c["status"] not in PATIENT_WITHDRAWABLE:
        raise HTTPException(409, f"A {c['status'].replace('_', ' ')} claim cannot be withdrawn")
    await _push(db, cid, "withdrawn", "patient")
    return {"id": cid, "status": "withdrawn"}


# ---- insurance desk (hospital / admin) ----
async def _desk_filter(db, user) -> dict:
    if user["role"] in ("admin", "super_admin"):
        return {"status": {"$ne": "draft"}}
    h = await db.hospitals.find_one({"user_id": user["id"]})
    if not h:
        raise HTTPException(404, "Complete your hospital profile first")
    return {"hospital_id": h["id"], "status": {"$ne": "draft"}}


@router.get("/desk/list")
async def desk_list(status: str | None = None, user: dict = Depends(staff_only)):
    db = get_db()
    q = await _desk_filter(db, user)
    if status:
        q["status"] = status
    return [_view(c) for c in await db.claims.find(q, {"_id": 0}).sort("updated_at", -1).limit(200).to_list(200)]


@router.patch("/desk/{cid}")
async def desk_update(cid: str, body: StatusIn, user: dict = Depends(staff_only)):
    db = get_db()
    q = await _desk_filter(db, user)
    c = await db.claims.find_one({**q, "id": cid})
    if not c:
        raise HTTPException(404, "Claim not found")
    allowed = STAFF_FLOW.get(c["status"], set())
    if body.status not in allowed:
        raise HTTPException(409, f"From '{c['status']}' you can move to: {sorted(allowed) or 'nothing (final)'}")
    extra: dict = {"remarks": body.remarks}
    if body.status == "approved":
        extra["approved_amount"] = c["amount_claimed"] if body.approved_amount is None else body.approved_amount
        if extra["approved_amount"] > c["amount_claimed"]:
            raise HTTPException(400, "Approved amount cannot exceed the claimed amount")
    elif body.status == "partially_approved":
        if body.approved_amount is None or not (0 < body.approved_amount < c["amount_claimed"]):
            raise HTTPException(400, "Partial approval needs an amount above 0 and below the claimed amount")
        extra["approved_amount"] = body.approved_amount
    elif body.status in ("rejected", "info_needed") and len(body.remarks.strip()) < 3:
        raise HTTPException(400, "Write the reason / what is needed in remarks")
    await _push(db, cid, body.status, user["role"], body.remarks, extra)
    amt = f" Approved: Rs {extra['approved_amount']:.0f}." if "approved_amount" in extra else ""
    await notify(db, await db.users.find_one({"id": c["user_id"]}), "Insurance claim update", f"Your claim is now '{body.status.replace('_', ' ')}'.{amt} {body.remarks}".strip(), "claim", ("app", "email"))
    await audit(db, user["id"], "claim_status", f"subject={c['user_id']}|{cid[:8]} -> {body.status}", role=user["role"])
    return {"id": cid, "status": body.status, **({"approved_amount": extra["approved_amount"]} if "approved_amount" in extra else {})}


@router.get("/{cid}")
async def get_claim(cid: str, user: dict = Depends(current_user)):
    db = get_db()
    if user["role"] == "patient":
        return _view(await _own(db, cid, user))
    if user["role"] not in ("hospital", "admin", "super_admin"):
        raise HTTPException(403, "Not allowed")
    c = await db.claims.find_one({**await _desk_filter(db, user), "id": cid})
    if not c:
        raise HTTPException(404, "Claim not found")
    return _view(c)