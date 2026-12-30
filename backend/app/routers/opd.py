"""Advanced OPD queue: live position + realistic wait time for the patient, skip / recall / no-show for the front desk, and a public display board."""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException

from ..common import audit, notify, now, today
from ..db import get_db
from ..deps import current_user, require_roles

router = APIRouter(tags=["opd"])
patient_only = require_roles("patient")
hospital_only = require_roles("hospital")

DEFAULT_MIN, MIN_MIN, MAX_MIN = 8, 2, 30


def _mins(a: str | None, b: str | None) -> float | None:
    try:
        return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds() / 60
    except Exception:
        return None


async def avg_service_min(db, hid: str, department: str) -> int:
    """Average real consultation time today at this desk (bounded), else a default."""
    durs = []
    async for t in db.hospital_tokens.find({"hospital_id": hid, "date": today(), "department": department, "status": "done"}, {"_id": 0, "serving_at": 1, "done_at": 1}):
        d = _mins(t.get("serving_at"), t.get("done_at"))
        if d is not None and d > 0:
            durs.append(d)
    if len(durs) < 3:
        return DEFAULT_MIN
    return int(min(MAX_MIN, max(MIN_MIN, round(sum(durs) / len(durs)))))


async def _position(db, t: dict) -> dict:
    base = {"hospital_id": t["hospital_id"], "date": today(), "department": t["department"]}
    avg = await avg_service_min(db, t["hospital_id"], t["department"])
    serving = await db.hospital_tokens.find_one({**base, "status": "serving"}, {"_id": 0, "number": 1})
    out = {"avg_min": avg, "now_serving": serving["number"] if serving else None}
    if t["status"] == "waiting":
        ahead = await db.hospital_tokens.count_documents({**base, "status": "waiting", "number": {"$lt": t["number"]}})
        out.update(people_ahead=ahead, est_wait_min=(ahead + (1 if serving else 0)) * avg if (ahead or serving) else 0)
    return out


@router.get("/opd/my")
async def my_tokens(user: dict = Depends(patient_only)):
    """Today's tokens of the patient with live position and estimated wait (the app polls this)."""
    db = get_db()
    out = []
    for t in await db.hospital_tokens.find({"user_id": user["id"], "date": today()}, {"_id": 0}).sort("created_at", -1).to_list(20):
        out.append({"id": t["id"], "hospital_id": t["hospital_id"], "hospital": t["hospital_name"], "department": t["department"], "number": t["number"], "status": t["status"], **await _position(db, t)})
    return out


@router.post("/opd/tokens/{tid}/cancel")
async def cancel_token(tid: str, user: dict = Depends(patient_only)):
    db = get_db()
    t = await db.hospital_tokens.find_one({"id": tid, "user_id": user["id"]})
    if not t:
        raise HTTPException(404, "Token not found")
    if t["status"] not in ("waiting", "skipped"):
        raise HTTPException(409, f"A {t['status']} token cannot be cancelled")
    await db.hospital_tokens.update_one({"id": tid}, {"$set": {"status": "cancelled", "done_at": now()}})
    return {"id": tid, "status": "cancelled"}


# ---- front desk ----
async def _desk(db, user):
    h = await db.hospitals.find_one({"user_id": user["id"]})
    if not h:
        raise HTTPException(404, "Complete your hospital profile first")
    return h


@router.get("/opd/me/console")
async def console(department: str = "OPD", user: dict = Depends(hospital_only)):
    """Front-desk view: who is being served, who is waiting (with names), skipped patients."""
    db = get_db()
    h = await _desk(db, user)
    toks = await db.hospital_tokens.find({"hospital_id": h["id"], "date": today(), "department": department}, {"_id": 0}).sort("number", 1).to_list(500)
    row = lambda t: {"id": t["id"], "number": t["number"], "name": t["patient_name"], "status": t["status"]}  # noqa: E731
    return {"department": department, "avg_min": await avg_service_min(db, h["id"], department),
            "serving": [row(t) for t in toks if t["status"] == "serving"], "waiting": [row(t) for t in toks if t["status"] == "waiting"],
            "skipped": [row(t) for t in toks if t["status"] == "skipped"], "done": sum(1 for t in toks if t["status"] == "done")}


async def _tok(db, h, tid):
    t = await db.hospital_tokens.find_one({"id": tid, "hospital_id": h["id"]})
    if not t:
        raise HTTPException(404, "Token not found")
    return t


@router.post("/opd/me/{tid}/skip")
async def skip(tid: str, user: dict = Depends(hospital_only)):
    """Patient did not show up when called: parked as 'skipped' so the queue keeps moving; they can be recalled."""
    db = get_db()
    h = await _desk(db, user)
    t = await _tok(db, h, tid)
    if t["status"] not in ("waiting", "serving"):
        raise HTTPException(409, f"A {t['status']} token cannot be skipped")
    await db.hospital_tokens.update_one({"id": tid}, {"$set": {"status": "skipped", "done_at": now()}})
    await notify(db, await db.users.find_one({"id": t["user_id"]}), "Token skipped", f"Token {t['number']} was skipped because you were not present. Ask the front desk to recall it.", "queue", ("app", "sms"))
    await audit(db, user["id"], "opd_skip", f"token {t['number']}", role=user["role"])
    return {"id": tid, "status": "skipped"}


@router.post("/opd/me/{tid}/recall")
async def recall(tid: str, user: dict = Depends(hospital_only)):
    """Puts a skipped patient back into the waiting line (keeps the original number, so they are served next)."""
    db = get_db()
    h = await _desk(db, user)
    t = await _tok(db, h, tid)
    if t["status"] != "skipped":
        raise HTTPException(409, "Only skipped tokens can be recalled")
    await db.hospital_tokens.update_one({"id": tid}, {"$set": {"status": "waiting", "alerted": False}, "$unset": {"done_at": ""}})
    await notify(db, await db.users.find_one({"id": t["user_id"]}), "Token recalled", f"Token {t['number']} is back in the queue. Please come to the desk now.", "queue", ("app", "sms"))
    return {"id": tid, "status": "waiting"}


@router.post("/opd/me/{tid}/done")
async def mark_done(tid: str, user: dict = Depends(hospital_only)):
    db = get_db()
    h = await _desk(db, user)
    t = await _tok(db, h, tid)
    if t["status"] != "serving":
        raise HTTPException(409, "Only the patient being served can be marked done")
    await db.hospital_tokens.update_one({"id": tid}, {"$set": {"status": "done", "done_at": now()}})
    return {"id": tid, "status": "done"}


# ---- public display board (for a waiting-room TV; no names, no login) ----
public = APIRouter(prefix="/public", tags=["public"])


@public.get("/opd-board/{hid}")
async def board(hid: str):
    db = get_db()
    h = await db.hospitals.find_one({"id": hid}, {"_id": 0, "name": 1})
    if not h:
        raise HTTPException(404, "Hospital not found")
    toks = await db.hospital_tokens.find({"hospital_id": hid, "date": today()}, {"_id": 0}).sort("number", 1).to_list(2000)
    depts: dict = {}
    for t in toks:
        d = depts.setdefault(t["department"], {"department": t["department"], "now_serving": None, "waiting": 0, "next": []})
        if t["status"] == "serving":
            d["now_serving"] = t["number"]
        elif t["status"] == "waiting":
            d["waiting"] += 1
            if len(d["next"]) < 5:
                d["next"].append(t["number"])
    return {"hospital": h["name"], "updated": now(), "departments": list(depts.values())}