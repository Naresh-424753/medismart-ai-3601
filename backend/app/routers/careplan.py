"""Chronic care plans: a daily checklist (readings, medicines, walk, diet) with check-ins, safety flags on dangerous readings,
missed-task nudges, an AI coach and a weekly summary for the treating doctor.  General health support, not a substitute for the doctor."""
import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..access import can_access
from ..common import audit, new_id, notify, now, today
from ..db import get_db
from ..deps import require_roles

router = APIRouter(prefix="/careplan", tags=["careplan"])
patient_only = require_roles("patient")
doctor_only = require_roles("doctor")

KINDS = {"vital_sugar", "vital_bp", "vital_peak", "medicine", "exercise", "diet", "check"}
TEMPLATES = {
    "diabetes": {"title": "Diabetes daily care", "goals": ["Keep fasting sugar in the range your doctor set", "Take medicines on time", "Walk 30 minutes a day", "Limit sweets and sugary drinks"],
                 "tasks": [("Fasting blood sugar", "vital_sugar", "07:00"), ("Morning medicines", "medicine", "08:00"), ("30-minute walk", "exercise", "18:00"),
                           ("Evening medicines", "medicine", "20:00"), ("No sugary drinks or sweets today", "diet", "21:00")]},
    "hypertension": {"title": "Blood pressure care", "goals": ["Check BP twice a day", "Take medicines on time", "Keep salt low", "Walk 30 minutes a day"],
                     "tasks": [("Morning BP reading", "vital_bp", "08:00"), ("Medicines", "medicine", "09:00"), ("30-minute walk", "exercise", "18:00"),
                               ("Low-salt food today", "diet", "20:00"), ("Evening BP reading", "vital_bp", "21:00")]},
    "asthma": {"title": "Asthma control", "goals": ["Use controller inhaler daily", "Track peak flow", "Avoid known triggers (dust, smoke)"],
               "tasks": [("Morning peak flow", "vital_peak", "08:00"), ("Controller inhaler", "medicine", "08:30"), ("Avoided triggers (smoke, dust)", "check", "20:00"),
                         ("Evening inhaler", "medicine", "21:00")]},
}


class TaskIn(BaseModel):
    title: str = Field(min_length=2, max_length=80)
    kind: str = "check"
    times: list[str] = Field(default_factory=lambda: ["09:00"], max_length=4)


class PlanIn(BaseModel):
    condition: str = Field(default="custom", max_length=30)
    title: str = Field(default="", max_length=80)
    tasks: list[TaskIn] | None = None


class AssignIn(PlanIn):
    patient_user_id: str
    note: str = Field(default="", max_length=300)


class CheckIn(BaseModel):
    task_id: str
    done: bool = True
    value: str | None = Field(default=None, max_length=20)
    note: str = Field(default="", max_length=200)


def _tasks(body: PlanIn) -> list[dict]:
    if body.tasks:
        src = [(t.title, t.kind, t.times) for t in body.tasks]
    elif body.condition in TEMPLATES:
        src = [(t, k, [tm]) for t, k, tm in TEMPLATES[body.condition]["tasks"]]
    else:
        raise HTTPException(400, f"Pick a condition from {sorted(TEMPLATES)} or send your own tasks")
    out = []
    for title, kind, times in src:
        if kind not in KINDS:
            raise HTTPException(400, f"task kind must be one of {sorted(KINDS)}")
        if any(not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t) for t in times):
            raise HTTPException(400, "times must look like 07:30")
        out.append({"id": new_id()[:8], "title": title, "kind": kind, "times": times})
    return out


def flag_value(kind: str, value: str | None) -> dict | None:
    """Safety net for dangerous readings. Deliberately conservative wording: it points to the doctor / emergency, it never diagnoses."""
    if not value:
        return None
    try:
        if kind == "vital_sugar":
            v = float(value)
            if v < 70:
                return {"level": "urgent", "message": f"Sugar {v:g} mg/dL is LOW. If you feel shaky, sweaty or confused, take 15 g fast sugar (3 glucose tablets or half a cup of juice) now, recheck in 15 minutes and call your doctor. Call 112 if you cannot stay awake."}
            if v >= 300:
                return {"level": "urgent", "message": f"Sugar {v:g} mg/dL is very HIGH. Drink water, do not skip medicines, and contact your doctor today. Go to a hospital if you vomit, breathe fast or feel drowsy."}
            if v >= 200:
                return {"level": "watch", "message": f"Sugar {v:g} mg/dL is high. Note what you ate and tell your doctor if it stays high."}
        elif kind == "vital_bp":
            m = re.fullmatch(r"(\d{2,3})\s*/\s*(\d{2,3})", value.strip())
            if not m:
                raise HTTPException(400, "Blood pressure must look like 120/80")
            sys_, dia = int(m.group(1)), int(m.group(2))
            if sys_ >= 180 or dia >= 120:
                return {"level": "urgent", "message": f"BP {sys_}/{dia} is in a dangerous range. Sit down, rest 5 minutes and recheck. If it stays this high or you have chest pain, headache, weakness or blurred vision, call 112 now."}
            if sys_ < 90 or dia < 60:
                return {"level": "watch", "message": f"BP {sys_}/{dia} is low. Sit or lie down, drink fluids and tell your doctor, especially if you feel dizzy."}
            if sys_ >= 140 or dia >= 90:
                return {"level": "watch", "message": f"BP {sys_}/{dia} is above the usual target. Recheck after resting and tell your doctor if it stays high."}
        elif kind == "vital_peak":
            float(value)
    except ValueError:
        raise HTTPException(400, "Enter the reading as a number")
    return None


async def _adherence(db, plan: dict, days: int = 7) -> dict:
    start = max((datetime.fromisoformat(plan["created_at"]).date()), (datetime.now().date() - timedelta(days=days - 1)))
    span = (datetime.now().date() - start).days + 1
    cis = await db.care_checkins.find({"plan_id": plan["id"], "date": {"$gte": start.isoformat()}, "done": True}, {"_id": 0}).to_list(5000)
    per = {}
    for t in plan["tasks"]:
        done = len({c["date"] for c in cis if c["task_id"] == t["id"]})
        per[t["id"]] = {"title": t["title"], "done_days": done, "of": span, "pct": round(100 * done / span) if span else 0}
    total = sum(v["done_days"] for v in per.values())
    expected = span * len(plan["tasks"])
    return {"pct": round(100 * total / expected) if expected else 0, "days": span, "tasks": per}


async def _view(db, plan: dict) -> dict:
    cis = {c["task_id"]: c for c in await db.care_checkins.find({"plan_id": plan["id"], "date": today()}, {"_id": 0}).to_list(100)}
    tasks = [{**t, "done": bool(cis.get(t["id"], {}).get("done")), "value": cis.get(t["id"], {}).get("value")} for t in plan["tasks"]]
    return {**{k: v for k, v in plan.items() if k != "_id"}, "tasks": tasks, "adherence": await _adherence(db, plan)}


async def _create(db, user_id: str, body: PlanIn, by: dict, note: str = "") -> dict:
    tpl = TEMPLATES.get(body.condition, {})
    plan = {"id": new_id(), "user_id": user_id, "condition": body.condition, "title": body.title or tpl.get("title") or "My care plan", "goals": tpl.get("goals", []),
            "tasks": _tasks(body), "active": True, "created_by": by["role"], "doctor_user_id": by["id"] if by["role"] == "doctor" else None, "doctor_name": by["name"] if by["role"] == "doctor" else None,
            "note": note, "created_at": now()}
    await db.care_plans.insert_one(dict(plan))
    plan.pop("_id", None)
    return plan


@router.get("/templates")
async def templates(user: dict = Depends(patient_only)):
    return [{"condition": k, "title": v["title"], "goals": v["goals"], "tasks": [{"title": t, "kind": kd, "times": [tm]} for t, kd, tm in v["tasks"]]} for k, v in TEMPLATES.items()]


@router.post("", status_code=201)
async def create_plan(body: PlanIn, user: dict = Depends(patient_only)):
    db = get_db()
    if await db.care_plans.count_documents({"user_id": user["id"], "active": True}) >= 5:
        raise HTTPException(409, "You already have 5 active plans")
    plan = await _create(db, user["id"], body, user)
    await audit(db, user["id"], "careplan_create", body.condition, role=user["role"])
    return plan


@router.get("")
async def my_plans(user: dict = Depends(patient_only)):
    db = get_db()
    return [await _view(db, p) for p in await db.care_plans.find({"user_id": user["id"], "active": True}, {"_id": 0}).sort("created_at", -1).to_list(10)]


@router.delete("/{pid}")
async def stop_plan(pid: str, user: dict = Depends(patient_only)):
    r = await get_db().care_plans.update_one({"id": pid, "user_id": user["id"]}, {"$set": {"active": False, "stopped_at": now()}})
    if not r.matched_count:
        raise HTTPException(404, "Plan not found")
    return {"stopped": pid}


@router.post("/{pid}/checkin")
async def checkin(pid: str, body: CheckIn, user: dict = Depends(patient_only)):
    db = get_db()
    plan = await db.care_plans.find_one({"id": pid, "user_id": user["id"], "active": True})
    task = next((t for t in (plan or {}).get("tasks", []) if t["id"] == body.task_id), None)
    if not task:
        raise HTTPException(404, "Plan or task not found")
    flag = flag_value(task["kind"], body.value) if body.done else None
    key = {"plan_id": pid, "task_id": body.task_id, "date": today()}
    rec = {**key, "user_id": user["id"], "done": body.done, "value": body.value, "note": body.note, "ts": now()}
    entry = {"value": body.value, "ts": now()} if body.value else None
    if await db.care_checkins.find_one(key):
        # the latest value is shown, but every reading of the day is kept so a dangerous one cannot be overwritten by a later normal one
        await db.care_checkins.update_one(key, {"$set": rec, **({"$push": {"readings": entry}} if entry else {})})
    else:
        await db.care_checkins.insert_one({**rec, "readings": [entry] if entry else []})
    if flag and flag["level"] == "urgent":
        await notify(db, user, "Check your reading", flag["message"], "careplan", ("app", "sms"))
        if plan.get("doctor_user_id"):
            doc = await db.users.find_one({"id": plan["doctor_user_id"]})
            await notify(db, doc, "Patient reading needs attention", f"{user['name']}: {task['title']} = {body.value}. {flag['message']}", "careplan", ("app",))
        await audit(db, user["id"], "careplan_urgent_reading", f"{task['kind']}={body.value}", role=user["role"])
    return {"ok": True, "flag": flag}


# ---- AI coach ----
def _rule_coach(plan: dict, adh: dict) -> str:
    low = [v["title"] for v in adh["tasks"].values() if v["pct"] < 50]
    if adh["pct"] >= 80:
        head = f"Great work: you completed {adh['pct']}% of your plan in the last {adh['days']} day(s). Keep the same routine."
    elif adh["pct"] >= 50:
        head = f"You are at {adh['pct']}%. A little more consistency will help."
    else:
        head = f"You completed {adh['pct']}% of your plan. That is okay, let's restart with small steps today."
    tail = (" Tasks to focus on: " + ", ".join(low) + ".") if low else ""
    return head + tail + " Tell your doctor about any reading that worries you. This is general support, not medical advice."


@router.get("/{pid}/coach")
async def coach(pid: str, user: dict = Depends(patient_only)):
    from ..services import assistant
    db = get_db()
    plan = await db.care_plans.find_one({"id": pid, "user_id": user["id"]}, {"_id": 0})
    if not plan:
        raise HTTPException(404, "Plan not found")
    adh = await _adherence(db, plan)
    vals = [f"{c['date']} {c['value']}" for c in await db.care_checkins.find({"plan_id": pid, "done": True, "value": {"$ne": None}}, {"_id": 0}).sort("date", -1).limit(8).to_list(8)]
    facts = f"Condition: {plan['condition']}. Adherence {adh['pct']}% over {adh['days']} days. Per task: " + "; ".join(f"{v['title']} {v['pct']}%" for v in adh["tasks"].values()) + (". Recent readings: " + ", ".join(vals) if vals else "")
    txt = await assistant._llm("You are a supportive chronic-care coach in an Indian patient app. In under 90 words, in simple English, praise what is going well and give 2 practical tips for the weakest areas. "
                              "Never change medicines or doses, never diagnose. End by reminding the patient to follow their doctor's advice.", [{"role": "user", "content": facts}], 250, False)
    return {"coach": txt or _rule_coach(plan, adh), "source": "ai" if txt else "rules", "adherence_pct": adh["pct"]}


# ---- doctor side ----
@router.post("/assign", status_code=201)
async def assign(body: AssignIn, user: dict = Depends(doctor_only)):
    db = get_db()
    if not await can_access(db, user, body.patient_user_id, "summary"):
        raise HTTPException(403, "You can only assign plans to your own patients")
    if await db.care_plans.count_documents({"user_id": body.patient_user_id, "active": True}) >= 5:
        raise HTTPException(409, "Patient already has 5 active plans")
    plan = await _create(db, body.patient_user_id, body, user, body.note)
    await notify(db, await db.users.find_one({"id": body.patient_user_id}), "New care plan from your doctor", f"{user['name']} set up '{plan['title']}'. Open Care Plan to start.", "careplan", ("app", "email"))
    await audit(db, user["id"], "careplan_assign", f"subject={body.patient_user_id}|{body.condition}", role=user["role"])
    return plan


@router.get("/patient/{patient_user_id}/summary")
async def weekly_summary(patient_user_id: str, user: dict = Depends(doctor_only)):
    db = get_db()
    if not await can_access(db, user, patient_user_id, "summary"):
        raise HTTPException(403, "No access to this patient")
    out = []
    for plan in await db.care_plans.find({"user_id": patient_user_id, "active": True}, {"_id": 0}).to_list(10):
        adh = await _adherence(db, plan)
        rows = await db.care_checkins.find({"plan_id": plan["id"], "done": True, "value": {"$ne": None}}, {"_id": 0}).sort("date", -1).limit(14).to_list(14)
        kinds = {t["id"]: t["kind"] for t in plan["tasks"]}
        readings, flagged = [], []
        for r in rows:
            for e in (r.get("readings") or [{"value": r["value"]}]):
                readings.append({"date": r["date"], "task_id": r["task_id"], "value": e["value"]})
                try:
                    f = flag_value(kinds.get(r["task_id"], ""), e["value"])
                except HTTPException:
                    f = None
                if f:
                    flagged.append({"date": r["date"], "value": e["value"], "level": f["level"]})
        out.append({"plan_id": plan["id"], "title": plan["title"], "condition": plan["condition"], "adherence_pct": adh["pct"], "tasks": list(adh["tasks"].values()),
                    "readings": [{"date": r["date"], "task": next((t["title"] for t in plan["tasks"] if t["id"] == r["task_id"]), ""), "value": r["value"]} for r in readings], "flagged": flagged})
    return out


# ---- scheduler hook: due and missed nudges (once per task per day) ----
async def tick(db, nowl: datetime):
    d, mins = nowl.strftime("%Y-%m-%d"), nowl.hour * 60 + nowl.minute
    async for plan in db.care_plans.find({"active": True}):
        user = None
        for t in plan["tasks"]:
            for tm in t["times"]:
                h, m = map(int, tm.split(":"))
                due = h * 60 + m
                kind = "due" if due <= mins < due + 30 else "missed" if mins >= due + 120 else None
                if not kind:
                    continue
                key = {"plan_id": plan["id"], "task_id": t["id"], "date": d, "time": tm, "kind": kind}
                if await db.care_alerts.find_one(key):
                    continue
                if await db.care_checkins.find_one({"plan_id": plan["id"], "task_id": t["id"], "date": d, "done": True}):
                    continue
                await db.care_alerts.insert_one({**key, "ts": now()})
                user = user or await db.users.find_one({"id": plan["user_id"]})
                if kind == "due":
                    await notify(db, user, "Care plan reminder", f"{t['title']} ({tm})", "careplan", ("app",))
                else:
                    await notify(db, user, "You missed a care-plan task", f"{t['title']} was due at {tm}. Do it now if you can, then tick it in Care Plan.", "careplan", ("app",))