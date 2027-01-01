from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..common import log_event, new_id, notify, now
from ..db import get_db
from ..deps import current_user, require_roles
from ..services import report_analyzer as ra

router = APIRouter(prefix="/labs", tags=["laboratory"])
patient_only = require_roles("patient")
lab_only = require_roles("lab")

CATALOG = [
    {"id": "cbc", "name": "Complete Blood Count (CBC)", "price": 350, "type": "blood"},
    {"id": "lft", "name": "Liver Function Test (LFT)", "price": 600, "type": "blood"},
    {"id": "kft", "name": "Kidney Function Test (KFT)", "price": 650, "type": "blood"},
    {"id": "lipid", "name": "Lipid Profile", "price": 500, "type": "blood"},
    {"id": "thyroid", "name": "Thyroid Profile (T3, T4, TSH)", "price": 550, "type": "blood"},
    {"id": "sugar", "name": "Fasting Sugar + HbA1c", "price": 450, "type": "blood"},
    {"id": "vitd", "name": "Vitamin D", "price": 900, "type": "blood"},
    {"id": "b12", "name": "Vitamin B12", "price": 800, "type": "blood"},
    {"id": "urine", "name": "Urine Routine", "price": 150, "type": "urine"},
    {"id": "pkg_basic", "name": "Basic Health Package (CBC, Sugar, Lipid, LFT, KFT)", "price": 1799, "type": "package"},
    {"id": "pkg_senior", "name": "Senior Citizen Package", "price": 2999, "type": "package"},
]
STATUS_FLOW = ["booked", "sample_collected", "processing", "completed"]


async def snapshot(db, patient_user: dict) -> dict:
    """Minimum identity the lab needs on a request (no medical history): name, health ID, age, sex."""
    from .patients import age_from_dob
    p = await db.patients.find_one({"user_id": patient_user["id"]}, {"_id": 0}) or {}
    return {"patient_health_id": p.get("health_id"), "patient_age": age_from_dob(p.get("dob")), "patient_sex": p.get("sex")}


class BookIn(BaseModel):
    test_ids: list[str] = Field(min_length=1)
    home_collection: bool = False
    address: str = ""
    slot: str = ""  # free text e.g. "2026-11-02 08:00-10:00"


class ResultIn(BaseModel):
    text: str = ""
    values: dict[str, float] = {}


TEST_FIELDS = {  # which measured values each test reports (keys of report_analyzer.REFS); a package is the union of its tests
    "cbc": ["hemoglobin", "wbc", "rbc", "platelets", "hematocrit", "mpv", "rdw_cv", "esr"], "lft": ["alt", "ast", "alp", "bilirubin", "albumin", "ggt"],
    "kft": ["creatinine", "urea", "uric_acid", "bun", "egfr", "sodium", "potassium"], "lipid": ["total_cholesterol", "ldl", "hdl", "triglycerides"],
    "thyroid": ["tsh", "t3", "t4"], "sugar": ["glucose_fasting", "hba1c"], "vitd": ["vitamin_d"], "b12": ["vitamin_b12"],
    "urine": ["urine_ph", "urine_protein", "urine_specific_gravity", "pus_cells"],
}
TEST_FIELDS["pkg_basic"] = TEST_FIELDS["cbc"] + TEST_FIELDS["sugar"] + TEST_FIELDS["lipid"] + TEST_FIELDS["lft"] + TEST_FIELDS["kft"]
TEST_FIELDS["pkg_senior"] = TEST_FIELDS["pkg_basic"] + TEST_FIELDS["thyroid"] + TEST_FIELDS["vitd"] + TEST_FIELDS["b12"]
SAMPLE_OF = {"blood": "Blood (EDTA / serum)", "urine": "Urine", "package": "Blood + urine"}


async def get_catalog(db, active_only: bool = True) -> list[dict]:
    """The lab's test list. Seeded once from the built-in list, then managed by the lab (add tests, change rates)."""
    if await db.lab_tests.count_documents({}) == 0:
        for t in CATALOG:
            await db.lab_tests.insert_one({**t, "sample_type": SAMPLE_OF.get(t["type"], "Blood"), "tat_hours": 24, "active": True, "fields": TEST_FIELDS.get(t["id"], [])})
    q = {"active": True} if active_only else {}
    return await db.lab_tests.find(q, {"_id": 0}).sort("name", 1).to_list(500)


@router.get("/catalog")
async def catalog(user: dict = Depends(current_user)):
    return [{k: t.get(k) for k in ("id", "name", "price", "type", "sample_type", "tat_hours")} for t in await get_catalog(get_db())]


@router.post("/bookings", status_code=201)
async def book(body: BookIn, user: dict = Depends(patient_only)):
    tests = [t for t in await get_catalog(get_db()) if t["id"] in body.test_ids]
    if len(tests) != len(set(body.test_ids)):
        raise HTTPException(400, "Unknown test id")
    if body.home_collection and not body.address.strip():
        raise HTTPException(400, "Address is required for home collection")
    total = sum(t["price"] for t in tests) + (100 if body.home_collection else 0)
    db = get_db()
    doc = {"id": new_id(), "user_id": user["id"], "patient_name": user["name"], "tests": [{"id": t["id"], "name": t["name"], "price": t["price"]} for t in tests], "home_collection": body.home_collection,
           "address": body.address[:300], "slot": body.slot[:60], "total": total, "status": "booked", "verified": False, "report_id": None, "created_at": now(),
           "source": "patient", "priority": "routine", "ordered_by": None, "payment": {"status": "pending"}, **await snapshot(db, user)}
    await db.lab_bookings.insert_one(dict(doc))
    await log_event(db, user["id"], "lab", f"Booked lab tests: {', '.join(t['name'] for t in tests)}")
    doc.pop("_id", None)
    return doc


@router.get("/bookings")
async def list_bookings(status: str | None = None, user: dict = Depends(current_user)):
    q = {"user_id": user["id"]} if user["role"] == "patient" else {} if user["role"] in ("lab", "admin", "super_admin") else None
    if q is None:
        raise HTTPException(403, "Not available for your role")
    if status:
        q["status"] = status
    return await get_db().lab_bookings.find(q, {"_id": 0}).sort("created_at", -1).limit(200).to_list(200)


@router.get("/analytics")
async def lab_analytics(user: dict = Depends(lab_only)):
    db = get_db()
    bs = await db.lab_bookings.find({}, {"_id": 0}).to_list(5000)
    by_test: dict = {}
    for b in bs:
        for t in b["tests"]:
            by_test[t["name"]] = by_test.get(t["name"], 0) + 1
    reps = await db.reports.find({"source": "lab"}, {"_id": 0}).to_list(5000)
    abn: dict = {}
    for r in reps:
        for f in r["findings"]:
            if f["status"] != "normal":
                abn[f["test"]] = abn.get(f["test"], 0) + 1
    return {"bookings": len(bs), "by_status": {s: sum(1 for b in bs if b["status"] == s) for s in STATUS_FLOW}, "most_booked": sorted(by_test.items(), key=lambda x: -x[1])[:5],
            "most_abnormal": sorted(abn.items(), key=lambda x: -x[1])[:5], "revenue": sum(b["total"] for b in bs)}