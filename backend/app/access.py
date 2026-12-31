"""Who may see a patient's data? Patient himself; a doctor with a non-cancelled appointment or an active consent;
a family member / any grantee with an active consent covering the scope."""
from .common import now
from .services import audit_logger, ledger


# the most a role may ever see through patient consent, whatever the patient ticks
ROLE_SCOPE_CAP = {"nurse": {"summary", "vitals", "medicines"}}


async def can_access(db, viewer: dict, patient_user_id: str, scope: str = "summary") -> bool:
    ok = await _can_access(db, viewer, patient_user_id, scope)
    if viewer["id"] != patient_user_id:
        # every third-party read (and every refused attempt) goes to the patient's ledger AND to the tamper-proof audit chain
        if ok:
            await ledger.append(db, patient_user_id, "access_event", {"viewer_role": viewer["role"], "scope": scope}, actor=viewer["id"])
        await audit_logger.phi_event(db, viewer, patient_user_id, "phi_read" if ok else "phi_denied", scope)
    return ok


async def _can_access(db, viewer: dict, patient_user_id: str, scope: str = "summary") -> bool:
    if viewer["id"] == patient_user_id:
        return True
    if viewer["role"] in ("doctor",):
        appt = await db.appointments.find_one({"patient_user_id": patient_user_id, "doctor_user_id": viewer["id"], "status": {"$ne": "cancelled"}, "consent_revoked": {"$ne": True}})  # DPDP: patient can withdraw consent
        if appt:
            return True
    cap = ROLE_SCOPE_CAP.get(viewer["role"])
    if cap is not None and scope not in cap:  # least privilege: e.g. a nurse never reads uploaded documents or lab reports, even if shared
        return False
    q = {"patient_user_id": patient_user_id, "grantee_email": viewer["email"], "active": True}
    async for c in db.consents.find(q, {"_id": 0}):
        if scope in c["scopes"] and (not c.get("expires") or c["expires"] >= now()[:10]):
            return True
    return False