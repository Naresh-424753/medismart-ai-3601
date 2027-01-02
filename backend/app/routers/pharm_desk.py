"""Pharmacist desk: prescriptions, barcode-checked dispensing, batch stock with expiry, GST billing and returns, suppliers and purchase orders,
sales reports and the Schedule H / H1 / X register.

Safety rules built in:
* a pharmacist only sees prescriptions the patient presented (QR/code) or ordered from this pharmacy; every open is written to the PHI audit trail;
* every dispensed line needs a barcode scan that matches the prescribed medicine; a different brand or salt needs the prescribing doctor's approval;
* a prescription can never be filled beyond the prescribed quantity, even across pharmacies (atomic per-prescription fill counter);
* expired batches cannot be dispensed or billed; stock is taken first-expiry-first-out;
* patient allergy matches block the line until the pharmacist explicitly acknowledges them (recorded);
* Schedule H / H1 / X medicines are sold only against a prescription and every sale lands in a register.
"""
import csv
import io
import re
import secrets
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..common import audit, new_id, notify, now, today
from ..db import get_db
from ..deps import require_roles
from ..security import sign
from ..services import audit_logger, drugs

router = APIRouter(prefix="/pharm", tags=["pharmacist desk"])
pharm_only = require_roles("pharmacist")
doctor_only = require_roles("doctor")

SCHEDULES = ("none", "H", "H1", "X")
REGISTER = ("H", "H1", "X")
EXPIRY_WARN_DAYS = 60
RETURN_REASONS = ("wrong_item", "unused", "damaged", "expired", "other")
RESTOCK_REASONS = ("wrong_item", "unused")


# ---------------- helpers ----------------
def _w(user: dict):
    if not user.get("approved"):
        raise HTTPException(403, "Your pharmacist account is pending admin verification")


def _key(n: str) -> str:
    return re.sub(r"\b\d+(\.\d+)?\s*(mg|mcg|g|ml|iu)\b", "", (n or "").lower()).strip()


def _generic(n: str) -> str:
    k = _key(n)
    return drugs.ALIASES.get(k, k)


def _strengths(*parts: str) -> set[str]:
    return {re.sub(r"\s+", "", m.group(0)) for p in parts for m in re.finditer(r"\b\d+(\.\d+)?\s*(mg|mcg|g|ml|iu)\b", (p or "").lower())}


def _is_brand(n: str) -> bool:
    k = _key(n)
    return k in drugs.ALIASES and k not in drugs.DRUGS


def match_kind(item: dict, b: dict) -> str:
    """exact: this is what was prescribed · other: same or different medicine that needs the doctor's approval."""
    want_s, have_s = _strengths(item["name"], item.get("dose", "")), _strengths(b["name"], b.get("strength", ""))
    if want_s and have_s and not (want_s & have_s):
        return "other"
    if _is_brand(item["name"]):
        ik, bk = _key(item["name"]), _key(b["name"])
        return "exact" if bk == ik or bk.startswith(ik + " ") or ik.startswith(bk + " ") else "other"
    want = _generic(item["name"])
    return "exact" if want in (_generic(b["name"]), _generic(b.get("salt", ""))) or (want and want in _key(b.get("salt", ""))) else "other"


def sub_matches(sub: dict, b: dict) -> bool:
    have = {_generic(b["name"]), _generic(b.get("salt", "")), _key(b["name"]), _key(b.get("salt", ""))}
    if not ({_generic(sub["name"]), _key(sub["name"]), _generic(sub.get("salt", "")), _key(sub.get("salt", ""))} - {""}) & have:
        return False
    ws, hs = _strengths(sub["name"], sub.get("strength", "")), _strengths(b["name"], b.get("strength", ""))
    return not (ws and hs and not (ws & hs))


def _allergy(names: list[str], allergies: list[str]) -> list[dict]:
    out = []
    for n in names:
        if n and n.strip():
            out += [{"note": a["message"]} for a in drugs.check_allergies(n, allergies)]
    return out


def _expired(b: dict) -> bool:
    return bool(b.get("expiry")) and b["expiry"] < today()


def _flags(b: dict) -> dict:
    soon = (datetime.strptime(today(), "%Y-%m-%d") + timedelta(days=EXPIRY_WARN_DAYS)).strftime("%Y-%m-%d")
    exp = _expired(b)
    return {**b, "expired": exp, "expiring": bool(b.get("expiry")) and not exp and b["expiry"] <= soon}


async def _batches(db, uid: str) -> list[dict]:
    return await db.pharm_batches.find({"user_id": uid}, {"_id": 0}).to_list(5000)


def _low_products(rows: list[dict]) -> list[dict]:
    agg: dict[str, dict] = {}
    for b in rows:
        k = _generic(b["name"]) + "|" + ",".join(sorted(_strengths(b["name"], b.get("strength", ""))))
        a = agg.setdefault(k, {"name": b["name"], "salt": b.get("salt", ""), "quantity": 0, "min_qty": 0})
        if not _expired(b):
            a["quantity"] += b["quantity"]
        a["min_qty"] = max(a["min_qty"], b.get("min_qty", 10))
    return sorted([a for a in agg.values() if a["quantity"] <= a["min_qty"]], key=lambda a: a["quantity"])


async def _sync_legacy(db, uid: str, name: str):
    """Keep the older per-name stock list (used by online medicine orders) in step with the batch stock."""
    rows = [b for b in await _batches(db, uid) if _generic(b["name"]) == _generic(name)]
    sell = [b for b in rows if not _expired(b)]
    await db.pharmacy_stock.update_one({"user_id": uid, "name": name.lower()}, {"$set": {
        "name": name.lower(), "user_id": uid, "quantity": sum(b["quantity"] for b in sell), "price": min((b["mrp"] for b in sell), default=0),
        "expiry": min((b["expiry"] for b in sell if b.get("expiry") and b["quantity"] > 0), default=None), "updated": now()}, "$setOnInsert": {"id": new_id()}}, upsert=True)


async def _resolve(db, uid: str, barcode: str) -> list[dict]:
    """Sellable batches for a scanned barcode, earliest expiry first."""
    code = re.sub(r"\s+", "", barcode or "").upper()
    rows = [b for b in await _batches(db, uid) if (b.get("barcode") or "").upper() == code]
    if not rows:
        raise HTTPException(404, "This barcode is not in your stock. Add the batch under Stock first.")
    ok = sorted([b for b in rows if not _expired(b) and b["quantity"] > 0], key=lambda b: b.get("expiry") or "9999")
    if not ok:
        if all(_expired(b) for b in rows):
            raise HTTPException(409, f"{rows[0]['name']}: every batch is EXPIRED and cannot be dispensed or billed")
        raise HTTPException(409, f"{rows[0]['name']}: out of stock")
    return ok


def _allocate(batches: list[dict], need: int, name: str) -> list[tuple[dict, int]]:
    out, left = [], need
    for b in batches:
        take = min(left, b["quantity"])
        if take > 0:
            out.append((b, take))
            left -= take
        if left == 0:
            break
    if left:
        raise HTTPException(409, f"{name}: only {need - left} in stock, need {need}")
    return out


async def _claim_fill(db, rx_id: str, idx: int, n: int, cap: int):
    if not await db.rx_fills.find_one({"rx_id": rx_id, "idx": idx}):
        await db.rx_fills.insert_one({"id": new_id(), "rx_id": rx_id, "idx": idx, "qty": 0})
    r = await db.rx_fills.update_one({"rx_id": rx_id, "idx": idx, "qty": {"$lte": cap - n}}, {"$inc": {"qty": n}})
    if not r.matched_count:
        done = (await db.rx_fills.find_one({"rx_id": rx_id, "idx": idx}) or {}).get("qty", 0)
        raise HTTPException(409, f"This prescription allows {cap} in total and {done} were already given. Nothing more can be dispensed on it.")


async def _release_fill(db, rx_id: str, idx: int, n: int):
    await db.rx_fills.update_one({"rx_id": rx_id, "idx": idx}, {"$inc": {"qty": -n}})


def _money(x: float) -> float:
    return round(x + 1e-9, 2)


def price_lines(lines: list[dict], disc_pct: float) -> dict:
    """MRP is GST-inclusive in India: the tax is backed out of the price after discount."""
    out, gross, disc, taxable, gst = [], 0.0, 0.0, 0.0, 0.0
    for ln in lines:
        g = ln["mrp"] * ln["qty"]
        d = g * disc_pct / 100
        net = g - d
        tx = net / (1 + ln["gst"] / 100)
        out.append({**ln, "gross": _money(g), "discount": _money(d), "net": _money(net), "taxable": _money(tx), "gst_amount": _money(net - tx)})
        gross, disc, taxable, gst = gross + g, disc + d, taxable + tx, gst + (net - tx)
    return {"lines": out, "gross": _money(gross), "discount": _money(disc), "taxable": _money(taxable), "cgst": _money(gst / 2), "sgst": _money(gst / 2), "gst_total": _money(gst), "total": _money(gross - disc)}


async def _bill_no(db, uid: str) -> str:
    from pymongo import ReturnDocument
    y = today()[:4]
    c = await db.counters.find_one_and_update({"key": f"phbill:{uid}:{y}"}, {"$inc": {"n": 1}}, upsert=True, return_document=ReturnDocument.AFTER)
    return f"PB-{y}-{c['n']:06d}"


async def _take_stock(db, allocs: list[tuple[dict, int]]) -> list[tuple[dict, int]]:
    done = []
    for b, n in allocs:
        r = await db.pharm_batches.update_one({"id": b["id"], "quantity": {"$gte": n}}, {"$inc": {"quantity": -n}})
        if not r.matched_count:
            for b2, n2 in done:
                await db.pharm_batches.update_one({"id": b2["id"]}, {"$inc": {"quantity": n2}})
            raise HTTPException(409, f"{b['name']} (batch {b['batch_no']}) just ran out. Scan again.")
        done.append((b, n))
    return done


class PayIn(BaseModel):
    method: str = Field(default="cash", pattern=r"^(cash|upi|card)$")
    paid: bool = True


async def _create_bill(db, user: dict, lines: list[dict], disc_pct: float, pay: PayIn, patient: dict, rx: dict | None) -> dict:
    """lines: [{batch, qty, rx_idx?, substitute?}] already validated and stock already taken."""
    for ln in lines:
        if _expired(ln["batch"]):
            raise HTTPException(409, f"{ln['batch']['name']}: expired stock cannot be billed")
    priced = price_lines([{"name": l["batch"]["name"], "salt": l["batch"].get("salt", ""), "batch_id": l["batch"]["id"], "batch_no": l["batch"]["batch_no"], "expiry": l["batch"].get("expiry"),
                           "schedule": l["batch"].get("schedule", "none"), "mrp": l["batch"]["mrp"], "gst": l["batch"].get("gst", 12), "qty": l["qty"], "returned": 0,
                           "rx_idx": l.get("rx_idx"), "substitute": bool(l.get("substitute"))} for l in lines], disc_pct)
    ph = await db.pharmacies.find_one({"user_id": user["id"]}) or {}
    bill = {"id": new_id(), "bill_no": await _bill_no(db, user["id"]), "user_id": user["id"], "pharmacy_name": ph.get("name") or user["name"], "date": today(), "created_at": now(),
            "patient_name": patient.get("name") or "Walk-in", "patient_age": patient.get("age"), "patient_health_id": patient.get("health_id"), "rx_id": rx["rx_id"] if rx else None, "rx_code": rx["code"] if rx else None,
            "doctor_name": rx["doctor_name"] if rx else None, "discount_pct": disc_pct, **priced, "refunded": 0.0, "returns": [],
            "payment": {"method": pay.method, "status": "paid" if pay.paid else "pending", "paid_at": now() if pay.paid else None}, "billed_by": user["name"]}
    await db.pharm_bills.insert_one(dict(bill))
    for ln in bill["lines"]:
        if ln["schedule"] in REGISTER:
            await db.pharm_sched.insert_one({"id": new_id(), "user_id": user["id"], "date": bill["date"], "ts": now(), "schedule": ln["schedule"], "bill_no": bill["bill_no"], "drug": ln["name"], "salt": ln["salt"],
                                             "batch_no": ln["batch_no"], "qty": ln["qty"], "returned": 0, "patient_name": bill["patient_name"], "patient_age": bill["patient_age"], "patient_health_id": bill["patient_health_id"],
                                             "doctor_name": bill["doctor_name"], "doctor_license": (rx or {}).get("doctor_license"), "rx_code": bill["rx_code"], "dispensed_by": user["name"]})
    for n in {l["batch"]["name"] for l in lines}:
        await _sync_legacy(db, user["id"], n)
    await audit(db, user["id"], "pharm_bill", f"{bill['bill_no']}|total={bill['total']}|rx={bill['rx_code'] or '-'}", role=user["role"])
    bill.pop("_id", None)
    return bill


# ---------------- prescriptions ----------------
async def _snapshot_rx(db, user: dict, rx: dict, source: str) -> dict:
    pu = await db.users.find_one({"id": rx["patient_user_id"]}) or {}
    pp = await db.patients.find_one({"user_id": rx["patient_user_id"]}) or {}
    from .patients import age_from_dob
    du = await db.doctors.find_one({"user_id": rx["doctor_user_id"]}) or {}
    allergies = [a["name"] for a in pp.get("allergies", []) if a.get("name")]
    items, warn = [], []
    for i, it in enumerate(rx["items"]):
        qty = max(1, len(it.get("times") or [1]) * max(1, int(it.get("duration_days") or 1)))
        al = _allergy([it["name"]], allergies)
        warn += [a["note"] for a in al]
        items.append({"idx": i, "name": it["name"], "dose": it.get("dose", ""), "times": it.get("times", []), "duration_days": it.get("duration_days", 1), "instructions": it.get("instructions", ""),
                      "qty_prescribed": qty, "qty_dispensed": 0, "allergy": bool(al), "substitute": None})
    doc = {"id": new_id(), "user_id": user["id"], "rx_id": rx["id"], "code": rx["code"], "source": source, "status": "pending", "date": today(), "created_at": now(),
           "patient_user_id": rx["patient_user_id"], "patient_name": pu.get("name"), "patient_health_id": pp.get("health_id"), "patient_age": age_from_dob(pp.get("dob")), "patient_sex": pp.get("sex"),
           "allergies": allergies, "allergy_warnings": warn, "interaction_warnings": rx.get("warnings", []), "doctor_user_id": rx["doctor_user_id"], "doctor_name": rx["doctor_name"],
           "doctor_license": du.get("license_no"), "diagnosis": rx.get("diagnosis", ""), "items": items, "bills": []}
    await db.pharm_rx.insert_one(dict(doc))
    doc.pop("_id", None)
    return doc


async def _sync_orders(db, user: dict):
    ph = await db.pharmacies.find_one({"user_id": user["id"]})
    if not ph:
        return
    for o in await db.med_orders.find({"pharmacy_id": ph["id"], "rx_id": {"$ne": None}}).to_list(500):
        if o.get("status") == "rejected" or await db.pharm_rx.find_one({"user_id": user["id"], "rx_id": o["rx_id"]}):
            continue
        rx = await db.prescriptions.find_one({"id": o["rx_id"], "patient_user_id": o["user_id"]})
        if rx:
            await _snapshot_rx(db, user, rx, "order")
            await audit_logger.phi_event(db, user, rx["patient_user_id"], "pharmacy_rx_received", f"{rx['code']}|order")


async def _remaining(db, r: dict) -> list[dict]:
    out = []
    for it in r["items"]:
        f = await db.rx_fills.find_one({"rx_id": r["rx_id"], "idx": it["idx"]}) or {}
        given = f.get("qty", 0)
        out.append({**it, "qty_dispensed": given, "remaining": max(0, it["qty_prescribed"] - given)})
    return out


def _status(items: list[dict]) -> str:
    if all(i["remaining"] == 0 for i in items):
        return "dispensed"
    return "partial" if any(i["qty_dispensed"] > 0 for i in items) else None


async def _mine(db, user: dict, pid: str) -> dict:
    r = await db.pharm_rx.find_one({"id": pid, "user_id": user["id"]})
    if not r:
        raise HTTPException(404, "Prescription not found")
    return r


@router.get("/rx")
async def list_rx(status: str | None = None, q: str | None = None, user: dict = Depends(pharm_only)):
    db = get_db()
    await _sync_orders(db, user)
    rows = await db.pharm_rx.find({"user_id": user["id"]}, {"_id": 0}).to_list(1000)
    if status == "active":
        rows = [r for r in rows if r["status"] in ("pending", "ready", "partial")]
    elif status:
        rows = [r for r in rows if r["status"] == status]
    if q:
        s = q.lower().strip()
        rows = [r for r in rows if s in (r.get("patient_name") or "").lower() or s in (r.get("patient_health_id") or "").lower() or s in r["code"].lower()]
    rank = {"pending": 0, "partial": 1, "ready": 2, "dispensed": 3}
    rows.sort(key=lambda r: (rank.get(r["status"], 9), r["created_at"]))
    for r in rows:
        r["items"] = await _remaining(db, r)
    return rows


class OpenIn(BaseModel):
    code: str = Field(min_length=4, max_length=40)


@router.post("/rx/open", status_code=201)
async def open_rx(body: OpenIn, user: dict = Depends(pharm_only)):
    """The patient shows the prescription QR / code at the counter. Only someone holding the signed code can open it."""
    _w(user)
    db = get_db()
    code = re.sub(r"\s+", "", body.code).upper()
    rx = await db.prescriptions.find_one({"code": code})
    if not rx or rx.get("sig") != sign(code):
        raise HTTPException(404, "Invalid or tampered prescription code")
    have = await db.pharm_rx.find_one({"user_id": user["id"], "rx_id": rx["id"]})
    await audit_logger.phi_event(db, user, rx["patient_user_id"], "pharmacy_rx_open", code)
    if have:
        have.pop("_id", None)
        have["items"] = await _remaining(db, have)
        return have
    r = await _snapshot_rx(db, user, rx, "counter")
    r["items"] = await _remaining(db, r)
    return r


@router.get("/rx/{pid}")
async def rx_detail(pid: str, user: dict = Depends(pharm_only)):
    db = get_db()
    r = await _mine(db, user, pid)
    r.pop("_id", None)
    r["items"] = await _remaining(db, r)
    r["substitutions"] = await db.pharm_subs.find({"pharm_rx_id": pid}, {"_id": 0}).sort("created_at", -1).to_list(50)
    await audit_logger.phi_event(db, user, r["patient_user_id"], "pharmacy_rx_view", r["code"])
    return r


@router.post("/rx/{pid}/ready")
async def mark_ready(pid: str, user: dict = Depends(pharm_only)):
    _w(user)
    db = get_db()
    r = await _mine(db, user, pid)
    if r["status"] != "pending":
        raise HTTPException(409, f"Prescription is already {r['status']}")
    await db.pharm_rx.update_one({"id": pid}, {"$set": {"status": "ready", "ready_at": now()}})
    await notify(db, await db.users.find_one({"id": r["patient_user_id"]}), "Medicines ready", f"Your medicines for prescription {r['code']} are ready for pickup.", "order")
    return {"status": "ready"}


# ---- substitutes (doctor must approve) ----
class SubIn(BaseModel):
    idx: int = Field(ge=0)
    name: str = Field(min_length=2, max_length=80)
    salt: str = Field(default="", max_length=120)
    strength: str = Field(default="", max_length=30)
    reason: str = Field(default="Not in stock", max_length=200)


@router.post("/rx/{pid}/substitute", status_code=201)
async def request_substitute(pid: str, body: SubIn, user: dict = Depends(pharm_only)):
    _w(user)
    db = get_db()
    r = await _mine(db, user, pid)
    if body.idx >= len(r["items"]):
        raise HTTPException(400, "No such medicine on this prescription")
    if r["status"] == "dispensed":
        raise HTTPException(409, "Prescription already fully dispensed")
    if await db.pharm_subs.find_one({"pharm_rx_id": pid, "idx": body.idx, "status": "pending"}):
        raise HTTPException(409, "A substitute request is already waiting for the doctor")
    it = r["items"][body.idx]
    al = _allergy([body.name, body.salt], r.get("allergies", []))
    s = {"id": new_id(), "pharm_rx_id": pid, "rx_id": r["rx_id"], "pharmacy_user_id": user["id"], "doctor_user_id": r["doctor_user_id"], "patient_name": r["patient_name"], "idx": body.idx, "original": it["name"],
         "name": body.name.strip(), "salt": body.salt.strip(), "strength": body.strength.strip(), "reason": body.reason.strip(), "allergy_flags": [a["note"] for a in al], "status": "pending", "created_at": now()}
    await db.pharm_subs.insert_one(dict(s))
    await notify(db, await db.users.find_one({"id": r["doctor_user_id"]}), "Substitute medicine needs your approval",
                 f"{user['name']} (pharmacy) asks to give {s['name']} instead of {it['name']} for {r['patient_name']} (Rx {r['code']}). Reason: {s['reason']}.", "prescription", ("app", "email"))
    await audit(db, user["id"], "pharm_sub_request", f"{r['code']}|{it['name']}->{s['name']}", role=user["role"])
    s.pop("_id", None)
    return s


@router.get("/substitutions")
async def doctor_subs(status: str = "pending", user: dict = Depends(doctor_only)):
    q = {"doctor_user_id": user["id"]}
    if status != "all":
        q["status"] = status
    return await get_db().pharm_subs.find(q, {"_id": 0}).sort("created_at", -1).to_list(200)


class DecideIn(BaseModel):
    approve: bool
    note: str = Field(default="", max_length=300)


@router.post("/substitutions/{sid}/decide")
async def decide_sub(sid: str, body: DecideIn, user: dict = Depends(doctor_only)):
    db = get_db()
    s = await db.pharm_subs.find_one({"id": sid, "doctor_user_id": user["id"]})
    if not s:
        raise HTTPException(404, "Request not found")
    if s["status"] != "pending":
        raise HTTPException(409, f"Already {s['status']}")
    st = "approved" if body.approve else "denied"
    await db.pharm_subs.update_one({"id": sid}, {"$set": {"status": st, "decided_at": now(), "decided_by": user["name"], "note": body.note}})
    if body.approve:
        pr = await db.pharm_rx.find_one({"id": s["pharm_rx_id"]})
        if pr:
            items = pr["items"]
            items[s["idx"]]["substitute"] = {"name": s["name"], "salt": s["salt"], "strength": s["strength"], "sub_id": sid, "approved_by": user["name"], "at": now()}
            await db.pharm_rx.update_one({"id": pr["id"]}, {"$set": {"items": items}})
    await audit(db, user["id"], "pharm_sub_decision", f"{sid[:8]}|{st}", role=user["role"])
    await notify(db, await db.users.find_one({"id": s["pharmacy_user_id"]}), f"Substitute {st}", f"Dr. {user['name']} {st} {s['name']} instead of {s['original']} for {s['patient_name']}. {body.note}", "prescription")
    return {"status": st}


# ---- dispensing ----
class LineIn(BaseModel):
    idx: int = Field(ge=0)
    barcode: str = Field(min_length=3, max_length=60)
    qty: int = Field(ge=1, le=999)
    ack_allergy: bool = False


class DispenseIn(BaseModel):
    lines: list[LineIn] = Field(min_length=1, max_length=30)
    discount_pct: float = Field(default=0, ge=0, le=100)
    payment: PayIn = PayIn()


@router.post("/rx/{pid}/dispense", status_code=201)
async def dispense(pid: str, body: DispenseIn, user: dict = Depends(pharm_only)):
    _w(user)
    db = get_db()
    r = await _mine(db, user, pid)
    if r["status"] == "dispensed":
        raise HTTPException(409, "This prescription is already fully dispensed")
    seen = set()
    plan = []
    for ln in body.lines:
        if ln.idx >= len(r["items"]):
            raise HTTPException(400, "No such medicine on this prescription")
        if ln.idx in seen:
            raise HTTPException(400, "Send each medicine once per dispense")
        seen.add(ln.idx)
        it = r["items"][ln.idx]
        batches = await _resolve(db, user["id"], ln.barcode)
        head = batches[0]
        kind = match_kind(it, head)
        is_sub = False
        if kind != "exact":
            sub = it.get("substitute")
            if not (sub and sub_matches(sub, head)):
                raise HTTPException(409, f"WRONG MEDICINE: scanned {head['name']}, prescription says {it['name']}. Use 'Ask doctor for substitute' if it is unavailable.")
            is_sub = True
        al = _allergy([head["name"], head.get("salt", "")], r.get("allergies", []))
        if al and not ln.ack_allergy:
            raise HTTPException(409, f"ALLERGY WARNING for {r['patient_name']}: {al[0]['note']} Confirm with the patient or doctor, then tick 'allergy checked'.")
        plan.append((ln, it, is_sub, _allocate(batches, ln.qty, head["name"]), bool(al)))
    claimed = []
    try:
        for ln, it, _s, _a, _al in plan:
            await _claim_fill(db, r["rx_id"], ln.idx, ln.qty, it["qty_prescribed"])
            claimed.append((ln.idx, ln.qty))
    except HTTPException:
        for i, n in claimed:
            await _release_fill(db, r["rx_id"], i, n)
        raise
    taken = []
    try:
        for _ln, _it, _s, allocs, _al in plan:
            taken += await _take_stock(db, allocs)
    except HTTPException:
        for b, n in taken:
            await db.pharm_batches.update_one({"id": b["id"]}, {"$inc": {"quantity": n}})
        for i, n in claimed:
            await _release_fill(db, r["rx_id"], i, n)
        raise
    lines = [{"batch": b, "qty": n, "rx_idx": ln.idx, "substitute": is_sub} for ln, _it, is_sub, allocs, _al in plan for b, n in allocs]
    bill = await _create_bill(db, user, lines, body.discount_pct, body.payment, {"name": r["patient_name"], "age": r["patient_age"], "health_id": r["patient_health_id"]}, r)
    fresh = await _remaining(db, r)
    st = _status(fresh) or r["status"]
    await db.pharm_rx.update_one({"id": pid}, {"$set": {"status": st, "last_dispensed_at": now(), "last_dispensed_date": today()}, "$push": {"bills": bill["bill_no"]}})
    for ln, _it, _s, _a, had_al in plan:
        if had_al:
            await audit(db, user["id"], "pharm_allergy_ack", f"{r['code']}|item={ln.idx}", role=user["role"])
    await notify(db, await db.users.find_one({"id": r["patient_user_id"]}), "Medicines dispensed", f"{bill['pharmacy_name']} gave your medicines for prescription {r['code']} (bill {bill['bill_no']}, ₹{bill['total']}).", "order")
    await audit_logger.phi_event(db, user, r["patient_user_id"], "pharmacy_dispense", f"{r['code']}|{bill['bill_no']}")
    return {"status": st, "bill": bill, "items": fresh}


# ---------------- OTC sale ----------------
class SaleLine(BaseModel):
    barcode: str = Field(min_length=3, max_length=60)
    qty: int = Field(ge=1, le=999)


class SaleIn(BaseModel):
    lines: list[SaleLine] = Field(min_length=1, max_length=30)
    patient_name: str = Field(default="", max_length=80)
    discount_pct: float = Field(default=0, ge=0, le=100)
    payment: PayIn = PayIn()


@router.post("/sales", status_code=201)
async def otc_sale(body: SaleIn, user: dict = Depends(pharm_only)):
    """Counter sale without a prescription. Schedule H / H1 / X medicines are refused: they go through a prescription."""
    _w(user)
    db = get_db()
    allocs = []
    for ln in body.lines:
        batches = await _resolve(db, user["id"], ln.barcode)
        if batches[0].get("schedule", "none") in REGISTER:
            raise HTTPException(409, f"{batches[0]['name']} is Schedule {batches[0]['schedule']}: it can only be given against a prescription.")
        allocs += _allocate(batches, ln.qty, batches[0]["name"])
    taken = await _take_stock(db, allocs)
    try:
        bill = await _create_bill(db, user, [{"batch": b, "qty": n} for b, n in taken], body.discount_pct, body.payment, {"name": body.patient_name.strip() or None}, None)
    except HTTPException:
        for b, n in taken:
            await db.pharm_batches.update_one({"id": b["id"]}, {"$inc": {"quantity": n}})
        raise
    return bill


# ---------------- billing / returns ----------------
@router.get("/bills")
async def bills(status: str | None = None, date: str | None = None, q: str | None = None, user: dict = Depends(pharm_only)):
    rows = await get_db().pharm_bills.find({"user_id": user["id"]}, {"_id": 0}).sort("created_at", -1).to_list(500)
    if status:
        rows = [b for b in rows if b["payment"]["status"] == status]
    if date:
        rows = [b for b in rows if b["date"] == date]
    if q:
        s = q.lower()
        rows = [b for b in rows if s in b["bill_no"].lower() or s in (b.get("patient_name") or "").lower()]
    return rows[:200]


@router.post("/bills/{bid}/payment")
async def pay_bill(bid: str, body: PayIn, user: dict = Depends(pharm_only)):
    _w(user)
    db = get_db()
    b = await db.pharm_bills.find_one({"id": bid, "user_id": user["id"]})
    if not b:
        raise HTTPException(404, "Bill not found")
    if b["payment"]["status"] == "paid":
        raise HTTPException(409, "Already paid")
    await db.pharm_bills.update_one({"id": bid}, {"$set": {"payment": {"method": body.method, "status": "paid", "paid_at": now()}}})
    await audit(db, user["id"], "pharm_payment", f"{b['bill_no']}|{body.method}", role=user["role"])
    return {"ok": True}


class RetLine(BaseModel):
    line_idx: int = Field(ge=0)
    qty: int = Field(ge=1, le=999)
    reason: str = Field(pattern=r"^(wrong_item|unused|damaged|expired|other)$")


class ReturnIn(BaseModel):
    lines: list[RetLine] = Field(min_length=1, max_length=30)
    note: str = Field(default="", max_length=200)


@router.post("/bills/{bid}/return")
async def return_items(bid: str, body: ReturnIn, user: dict = Depends(pharm_only)):
    """Refund is pro-rata of what was actually paid for the line. Only 'wrong_item' (a dispensing error) gives the quantity back to the prescription; only
    'wrong_item' and 'unused' unexpired stock goes back on the shelf. Damaged or expired returns are written off."""
    _w(user)
    db = get_db()
    b = await db.pharm_bills.find_one({"id": bid, "user_id": user["id"]})
    if not b:
        raise HTTPException(404, "Bill not found")
    refund, rec, seen = 0.0, [], set()
    for rl in body.lines:
        if rl.line_idx >= len(b["lines"]) or rl.line_idx in seen:
            raise HTTPException(400, "Bad line in return")
        seen.add(rl.line_idx)
        ln = b["lines"][rl.line_idx]
        if rl.qty > ln["qty"] - ln.get("returned", 0):
            raise HTTPException(409, f"{ln['name']}: only {ln['qty'] - ln.get('returned', 0)} can still be returned")
        refund += ln["net"] / ln["qty"] * rl.qty
        rec.append((rl, ln))
    if b["payment"]["status"] != "paid":
        refund = 0.0  # nothing was paid, so nothing to pay back; the bill is simply reduced
    refund = _money(refund)
    lines = b["lines"]
    for rl, _ln in rec:
        lines[rl.line_idx]["returned"] = lines[rl.line_idx].get("returned", 0) + rl.qty
    entry = {"at": now(), "by": user["name"], "refund": refund, "note": body.note, "lines": [{"line_idx": rl.line_idx, "qty": rl.qty, "reason": rl.reason} for rl, _ in rec]}
    r = await db.pharm_bills.update_one({"id": bid, "refunded": b["refunded"]}, {"$set": {"lines": lines, "refunded": _money(b["refunded"] + refund)}, "$push": {"returns": entry}})
    if not r.matched_count:
        raise HTTPException(409, "This bill was just changed by another return. Reload and try again.")
    for rl, ln in rec:
        batch = await db.pharm_batches.find_one({"id": ln["batch_id"]})
        if rl.reason in RESTOCK_REASONS and batch and not _expired(batch):
            await db.pharm_batches.update_one({"id": batch["id"]}, {"$inc": {"quantity": rl.qty}})
        if rl.reason == "wrong_item" and b.get("rx_id") is not None and ln.get("rx_idx") is not None:
            await _release_fill(db, b["rx_id"], ln["rx_idx"], rl.qty)
            await db.pharm_rx.update_one({"rx_id": b["rx_id"], "user_id": user["id"]}, {"$set": {"status": "partial"}})
        if ln.get("schedule") in REGISTER:
            await db.pharm_sched.update_one({"user_id": user["id"], "bill_no": b["bill_no"], "batch_no": ln["batch_no"]}, {"$inc": {"returned": rl.qty}})
        await _sync_legacy(db, user["id"], ln["name"])
    await audit(db, user["id"], "pharm_return", f"{b['bill_no']}|refund={refund}", role=user["role"])
    return {"refund": refund, "return": entry}


# ---------------- stock ----------------
class BatchIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    salt: str = Field(default="", max_length=120)
    strength: str = Field(default="", max_length=30)
    batch_no: str = Field(min_length=1, max_length=40)
    quantity: int = Field(ge=0, le=1_000_000)
    expiry: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    mrp: float = Field(ge=0, le=1_000_000)
    gst: float = Field(default=12, ge=0, le=28)
    schedule: str = Field(default="none", pattern=r"^(none|H|H1|X)$")
    barcode: str = Field(default="", max_length=60)
    min_qty: int = Field(default=10, ge=0)
    supplier_id: str | None = None


async def _new_batch(db, user: dict, b: BatchIn, supplier_id: str | None = None) -> dict:
    rows = await _batches(db, user["id"])
    code = re.sub(r"\s+", "", b.barcode).upper()
    if not code:
        same = next((x for x in rows if _key(x["name"]) == _key(b.name) and _strengths(x["name"], x.get("strength", "")) == _strengths(b.name, b.strength)), None)
        code = same["barcode"] if same and same.get("barcode") else "MB" + secrets.token_hex(4).upper()
    else:
        clash = next((x for x in rows if (x.get("barcode") or "").upper() == code and (_key(x["name"]) != _key(b.name))), None)
        if clash:
            raise HTTPException(409, f"Barcode {code} already belongs to {clash['name']}")
    if any((x.get("barcode") or "").upper() == code and x["batch_no"] == b.batch_no and x["expiry"] == b.expiry for x in rows):
        raise HTTPException(409, "This batch is already in stock. Adjust its quantity instead.")
    doc = {"id": new_id(), "user_id": user["id"], **b.model_dump(), "barcode": code, "supplier_id": supplier_id or b.supplier_id, "created_at": now()}
    await db.pharm_batches.insert_one(dict(doc))
    await _sync_legacy(db, user["id"], b.name)
    await audit(db, user["id"], "pharm_stock_add", f"{b.name}|{b.batch_no}|qty={b.quantity}", role=user["role"])
    doc.pop("_id", None)
    return doc


@router.get("/stock")
async def stock(user: dict = Depends(pharm_only)):
    rows = [_flags(b) for b in await _batches(get_db(), user["id"])]
    rows.sort(key=lambda b: (b["name"].lower(), b.get("expiry") or ""))
    return {"batches": rows, "low": _low_products(rows), "expiring": [b for b in rows if b["expiring"] and b["quantity"] > 0], "expired": [b for b in rows if b["expired"] and b["quantity"] > 0]}


@router.post("/stock", status_code=201)
async def add_batch(body: BatchIn, user: dict = Depends(pharm_only)):
    _w(user)
    return await _new_batch(get_db(), user, body)


class BatchPatch(BaseModel):
    delta: int | None = Field(default=None, ge=-1_000_000, le=1_000_000)
    reason: str = Field(default="", max_length=100)
    mrp: float | None = Field(default=None, ge=0)
    gst: float | None = Field(default=None, ge=0, le=28)
    min_qty: int | None = Field(default=None, ge=0)
    schedule: str | None = Field(default=None, pattern=r"^(none|H|H1|X)$")
    salt: str | None = None


@router.patch("/stock/{bid}")
async def patch_batch(bid: str, body: BatchPatch, user: dict = Depends(pharm_only)):
    _w(user)
    db = get_db()
    b = await db.pharm_batches.find_one({"id": bid, "user_id": user["id"]})
    if not b:
        raise HTTPException(404, "Batch not found")
    upd = {k: v for k, v in body.model_dump(exclude={"delta", "reason"}).items() if v is not None}
    if body.delta:
        if b["quantity"] + body.delta < 0:
            raise HTTPException(409, f"Only {b['quantity']} in this batch")
        r = await db.pharm_batches.update_one({"id": bid, "quantity": {"$gte": -body.delta}} if body.delta < 0 else {"id": bid}, {"$inc": {"quantity": body.delta}})
        if not r.matched_count:
            raise HTTPException(409, "Stock changed, reload")
        await audit(db, user["id"], "pharm_stock_adjust", f"{b['name']}|{b['batch_no']}|{body.delta:+d}|{body.reason}", role=user["role"])
    if upd:
        await db.pharm_batches.update_one({"id": bid}, {"$set": upd})
        await audit(db, user["id"], "pharm_stock_edit", f"{b['name']}|{b['batch_no']}|{','.join(upd)}", role=user["role"])
    await _sync_legacy(db, user["id"], b["name"])
    return _flags(await db.pharm_batches.find_one({"id": bid}, {"_id": 0}))


@router.delete("/stock/{bid}")
async def delete_batch(bid: str, user: dict = Depends(pharm_only)):
    _w(user)
    db = get_db()
    b = await db.pharm_batches.find_one({"id": bid, "user_id": user["id"]})
    if not b:
        raise HTTPException(404, "Batch not found")
    if b["quantity"] > 0:
        raise HTTPException(409, "Only empty batches can be removed. Write off the remaining quantity first.")
    await db.pharm_batches.delete_one({"id": bid})
    await audit(db, user["id"], "pharm_stock_remove", f"{b['name']}|{b['batch_no']}", role=user["role"])
    return {"ok": True}


# ---------------- suppliers and purchase orders ----------------
class SupplierIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    phone: str = Field(default="", max_length=20)
    gstin: str = Field(default="", max_length=20)
    address: str = Field(default="", max_length=200)


@router.get("/suppliers")
async def suppliers(user: dict = Depends(pharm_only)):
    return await get_db().pharm_suppliers.find({"user_id": user["id"]}, {"_id": 0}).sort("name", 1).to_list(500)


@router.post("/suppliers", status_code=201)
async def add_supplier(body: SupplierIn, user: dict = Depends(pharm_only)):
    _w(user)
    d = {"id": new_id(), "user_id": user["id"], **body.model_dump(), "created_at": now()}
    await get_db().pharm_suppliers.insert_one(dict(d))
    d.pop("_id", None)
    return d


class POLine(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    qty: int = Field(ge=1, le=1_000_000)
    rate: float = Field(default=0, ge=0)


class POIn(BaseModel):
    supplier_id: str
    lines: list[POLine] = Field(min_length=1, max_length=100)
    note: str = Field(default="", max_length=300)


@router.get("/purchase-orders")
async def list_pos(user: dict = Depends(pharm_only)):
    return await get_db().pharm_pos.find({"user_id": user["id"]}, {"_id": 0}).sort("created_at", -1).to_list(300)


@router.post("/purchase-orders", status_code=201)
async def create_po(body: POIn, user: dict = Depends(pharm_only)):
    _w(user)
    db = get_db()
    sup = await db.pharm_suppliers.find_one({"id": body.supplier_id, "user_id": user["id"]})
    if not sup:
        raise HTTPException(404, "Supplier not found")
    from pymongo import ReturnDocument
    y = today()[:4]
    c = await db.counters.find_one_and_update({"key": f"phpo:{user['id']}:{y}"}, {"$inc": {"n": 1}}, upsert=True, return_document=ReturnDocument.AFTER)
    lines = [l.model_dump() for l in body.lines]
    d = {"id": new_id(), "user_id": user["id"], "po_no": f"PO-{y}-{c['n']:04d}", "supplier_id": sup["id"], "supplier_name": sup["name"], "lines": lines, "note": body.note, "status": "ordered",
         "total": _money(sum(l["qty"] * l["rate"] for l in lines)), "created_at": now(), "date": today()}
    await db.pharm_pos.insert_one(dict(d))
    await audit(db, user["id"], "pharm_po_create", f"{d['po_no']}|{sup['name']}", role=user["role"])
    d.pop("_id", None)
    return d


class RecvLine(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    salt: str = ""
    strength: str = ""
    batch_no: str = Field(min_length=1, max_length=40)
    quantity: int = Field(ge=1)
    expiry: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    mrp: float = Field(ge=0)
    gst: float = Field(default=12, ge=0, le=28)
    schedule: str = Field(default="none", pattern=r"^(none|H|H1|X)$")
    barcode: str = ""


class ReceiveIn(BaseModel):
    lines: list[RecvLine] = Field(min_length=1, max_length=100)


@router.post("/purchase-orders/{poid}/receive")
async def receive_po(poid: str, body: ReceiveIn, user: dict = Depends(pharm_only)):
    _w(user)
    db = get_db()
    po = await db.pharm_pos.find_one({"id": poid, "user_id": user["id"]})
    if not po:
        raise HTTPException(404, "Purchase order not found")
    if po["status"] != "ordered":
        raise HTTPException(409, f"Order is already {po['status']}")
    for l in body.lines:
        if l.expiry < today():
            raise HTTPException(409, f"{l.name}: batch {l.batch_no} is already expired, do not accept it")
    made = [await _new_batch(db, user, BatchIn(**l.model_dump()), po["supplier_id"]) for l in body.lines]
    await db.pharm_pos.update_one({"id": poid}, {"$set": {"status": "received", "received_at": now(), "received_batches": [m["id"] for m in made]}})
    return {"status": "received", "batches": len(made)}


@router.post("/purchase-orders/{poid}/cancel")
async def cancel_po(poid: str, user: dict = Depends(pharm_only)):
    _w(user)
    db = get_db()
    po = await db.pharm_pos.find_one({"id": poid, "user_id": user["id"]})
    if not po:
        raise HTTPException(404, "Purchase order not found")
    if po["status"] != "ordered":
        raise HTTPException(409, f"Order is already {po['status']}")
    await db.pharm_pos.update_one({"id": poid}, {"$set": {"status": "cancelled"}})
    return {"status": "cancelled"}


# ---------------- dashboard + reports ----------------
@router.get("/dashboard")
async def dashboard(user: dict = Depends(pharm_only)):
    db = get_db()
    await _sync_orders(db, user)
    rx = await db.pharm_rx.find({"user_id": user["id"]}, {"_id": 0}).to_list(2000)
    t = today()
    rows = [_flags(b) for b in await _batches(db, user["id"])]
    bills = [b for b in await db.pharm_bills.find({"user_id": user["id"], "date": t}, {"_id": 0}).to_list(2000)]
    subs = await db.pharm_subs.find({"pharmacy_user_id": user["id"], "status": "pending"}, {"_id": 0}).to_list(100)
    return {"new_today": sum(1 for r in rx if r["date"] == t), "pending": sum(1 for r in rx if r["status"] in ("pending", "ready")), "partial": sum(1 for r in rx if r["status"] == "partial"),
            "dispensed_today": sum(1 for r in rx if r["status"] in ("dispensed", "partial") and r.get("last_dispensed_date") == t),
            "low_stock": _low_products(rows)[:10], "expiring": [b for b in rows if b["expiring"] and b["quantity"] > 0][:10], "expired": [b for b in rows if b["expired"] and b["quantity"] > 0][:10],
            "substitutions_waiting": len(subs), "sales_today": _money(sum(b["total"] - b["refunded"] for b in bills)), "bills_today": len(bills)}


def _in_period(d: str, date: str, period: str) -> bool:
    return d == date if period == "day" else d[:7] == date[:7]


@router.get("/reports/sales")
async def sales_report(period: str = "day", date: str | None = None, user: dict = Depends(pharm_only)):
    if period not in ("day", "month"):
        raise HTTPException(400, "period must be day or month")
    date = date or today()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise HTTPException(400, "date must be YYYY-MM-DD")
    bills = [b for b in await get_db().pharm_bills.find({"user_id": user["id"]}, {"_id": 0}).to_list(20000) if _in_period(b["date"], date, period)]
    by_method: dict[str, float] = {}
    by_day: dict[str, dict] = {}
    items: dict[str, dict] = {}
    for b in bills:
        net = b["total"] - b["refunded"]
        if b["payment"]["status"] == "paid":
            by_method[b["payment"]["method"]] = _money(by_method.get(b["payment"]["method"], 0) + net)
        d = by_day.setdefault(b["date"], {"date": b["date"], "bills": 0, "sales": 0.0})
        d["bills"] += 1
        d["sales"] = _money(d["sales"] + net)
        for ln in b["lines"]:
            k = ln["name"]
            i = items.setdefault(k, {"name": k, "qty": 0, "amount": 0.0})
            q = ln["qty"] - ln.get("returned", 0)
            i["qty"] += q
            i["amount"] = _money(i["amount"] + ln["net"] / ln["qty"] * q)
    return {"period": period, "date": date, "bills": len(bills), "gross": _money(sum(b["total"] for b in bills)), "refunds": _money(sum(b["refunded"] for b in bills)),
            "net": _money(sum(b["total"] - b["refunded"] for b in bills)), "gst": _money(sum(b["gst_total"] for b in bills)), "discount": _money(sum(b["discount"] for b in bills)),
            "pending_amount": _money(sum(b["total"] - b["refunded"] for b in bills if b["payment"]["status"] != "paid")), "by_method": by_method,
            "by_day": sorted(by_day.values(), key=lambda d: d["date"]), "top_items": sorted(items.values(), key=lambda i: -i["qty"])[:10]}


async def _register(db, uid: str, schedule: str | None, frm: str | None, to: str | None) -> list[dict]:
    if schedule and schedule not in REGISTER:
        raise HTTPException(400, "schedule must be H, H1 or X")
    rows = await db.pharm_sched.find({"user_id": uid}, {"_id": 0}).sort("ts", 1).to_list(50000)
    return [r for r in rows if (not schedule or r["schedule"] == schedule) and (not frm or r["date"] >= frm) and (not to or r["date"] <= to)]


@router.get("/reports/schedule")
async def schedule_report(schedule: str | None = None, frm: str | None = None, to: str | None = None, user: dict = Depends(pharm_only)):
    return await _register(get_db(), user["id"], schedule, frm, to)


def _cell(v) -> str:
    s = "" if v is None else str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


@router.get("/reports/schedule.csv")
async def schedule_csv(schedule: str | None = None, frm: str | None = None, to: str | None = None, user: dict = Depends(pharm_only)):
    rows = await _register(get_db(), user["id"], schedule, frm, to)
    out = io.StringIO()
    w = csv.writer(out)
    cols = ["date", "schedule", "bill_no", "drug", "salt", "batch_no", "qty", "returned", "patient_name", "patient_age", "patient_health_id", "doctor_name", "doctor_license", "rx_code", "dispensed_by"]
    w.writerow(cols)
    for r in rows:
        w.writerow([_cell(r.get(c)) for c in cols])
    await audit(get_db(), user["id"], "pharm_register_export", f"{schedule or 'all'}|{len(rows)} rows", role=user["role"])
    return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="schedule-register.csv"'})