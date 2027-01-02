import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api.js";
import { useAuth } from "../auth.jsx";
import { Alert, Badge, Card, Empty, Stat, toneFor, useAsync } from "../components/ui.jsx";
import SosButton from "../components/SosButton.jsx";
import PatientDashboard from "./PatientDashboard.jsx";
import { AdminHome, AmbulanceHome, BloodBankHome, HospitalHome } from "./Portals.jsx";
import LabDesk from "./LabDesk.jsx";
import PharmDesk, { SubstitutionInbox } from "./PharmDesk.jsx";

export default function Home() {
  const { user } = useAuth();
  switch (user.role) {
    case "patient": return <PatientDashboard />;
    case "doctor": return <DoctorHome />;
    case "family": return <FamilyHome />;
    case "nurse": return <FamilyHome nurse />;
    case "pharmacist": return <PharmDesk />;
    case "ambulance": return <AmbulanceHome />;
    case "hospital": return <HospitalHome />;
    case "lab": return <LabDesk />;
    case "blood_bank": return <BloodBankHome />;
    case "admin":
    case "super_admin": return <AdminHome />;
    default: return <Card title={`Welcome, ${user.name}`}><Empty>No workspace for role “{user.role}”.</Empty></Card>;
  }
}

function DoctorHome() {
  const [dash, setDash] = useState(null);
  const [patients, setPatients] = useState([]);
  const [open, setOpen] = useState(null);
  const { error, run } = useAsync();
  const load = () => run(async () => { setDash(await api("/doctor/dashboard")); setPatients(await api("/doctor/patients")); });
  useEffect(() => { load(); const t = setInterval(() => api("/doctor/dashboard").then(setDash).catch(() => {}), 30000); return () => clearInterval(t); }, []);
  const view = (uid, name) => run(async () => {
    const r = await api(`/doctor/patients/${uid}/record`);
    const vit = await api(`/vitals/latest?patient_id=${uid}`).catch(() => null);
    setOpen({ uid, name, r, vit });
  });
  const np = dash?.next_patient;
  return (
    <>
      <h1 className="text-xl font-bold">Doctor dashboard</h1>
      <Alert tone="error">{error}</Alert>
      {dash && !dash.approved && <Alert tone="warn">Your account is awaiting admin verification.</Alert>}
      <SubstitutionInbox />
      {dash && (
        <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
          <Stat label="Today's appointments" value={dash.today.length} />
          <Stat label="Seen" value={dash.today_done} />
          <Stat label="Still waiting" value={dash.today_pending} />
          <Stat label="Today's fees" value={`₹${dash.earnings.today.amount}`} sub={`this month ₹${dash.earnings.month.amount}`} />
        </div>
      )}
      {dash?.alerts?.length > 0 && (
        <Card title="Alerts">
          <ul className="space-y-1 text-sm">{dash.alerts.map((a, i) => <li key={i}><Badge tone={a.urgent ? "bad" : "info"}>{a.urgent ? "urgent" : "info"}</Badge> <b>{a.title}</b> · {a.body}</li>)}</ul>
        </Card>
      )}
      <Card title="Next patient">
        {!np ? <Empty>No one waiting today.</Empty> : (
          <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span><b className="text-base">{np.patient_name}</b> · {np.time} · Token #{np.token ?? "-"} · {np.mode === "video" ? "video" : "in person"}{np.reason && ` · ${np.reason}`}</span>
            <span className="flex gap-2"><button className="btn-ghost py-1" onClick={() => view(np.patient_user_id, np.patient_name)}>Open record</button><Link className="btn-primary py-1" to={`/prescribe?patient=${np.patient_user_id}`}>Write prescription</Link></span>
          </div>
        )}
      </Card>
      <Card title="Today's schedule" action={<Link to="/appointments" className="text-sm text-brand-700">Manage / schedule</Link>}>
        {dash?.today.length ? dash.today.map((a) => <p key={a.id} className="py-1 text-sm"><b>{a.time}</b> · Token #{a.token ?? "-"} · {a.patient_name} · {a.reason || "-"} · <Badge tone={a.status === "completed" ? "good" : "info"}>{a.status}</Badge>{a.video_url && <> · <Link className="text-brand-700 underline" to={`/call/${a.id}`}>Join call</Link></>}</p>) : <Empty>Nothing booked for today.</Empty>}
      </Card>
      {dash?.upcoming?.length > 0 && (
        <Card title="Coming days">
          <ul className="text-sm">{dash.upcoming.slice(0, 8).map((a) => <li key={a.id} className="py-0.5"><b>{a.date} {a.time}</b> · Token #{a.token ?? "-"} · {a.patient_name}</li>)}</ul>
        </Card>
      )}
      <Card title="My patients">
        {patients.length === 0 && <Empty>Patients appear after they book with you.</Empty>}
        <ul className="divide-y divide-slate-100 text-sm">
          {patients.map((p) => <li key={p.user_id} className="flex items-center justify-between py-2"><span><b>{p.name}</b> · {p.visits} visit(s) · last {p.last_visit}</span><button className="btn-ghost py-1" onClick={() => view(p.user_id, p.name)}>Open record</button></li>)}
        </ul>
      </Card>
      {open && (
        <Card title={open.name} action={<button className="btn-ghost py-1" onClick={() => setOpen(null)}>Close</button>}>
          <p className="mb-2 text-xs text-slate-500">You can see this record because the patient booked with you and agreed. Every view is logged for the patient.</p>
          <div className="grid gap-2 text-sm md:grid-cols-2">
            <p><b>Age / sex:</b> {open.r.age ?? "-"} / {open.r.sex || "-"}</p><p><b>Phone:</b> {open.r.phone || "-"}</p>
            <p><b>Blood group:</b> {open.r.blood_group || "-"}</p>
            <p><b>Allergies:</b> {open.r.allergies.join(", ") || "none recorded"}</p>
            <p><b>Past conditions:</b> {open.r.conditions.join(", ") || "none recorded"}</p>
            <p><b>Current medicines:</b> {open.r.medicines.map((m) => m.name).join(", ") || "none / not shared"}</p>
            {open.vit && <p className="md:col-span-2"><b>Latest vitals:</b> HR {open.vit.heart_rate ?? "-"} · SpO₂ {open.vit.spo2 ?? "-"} · BP {open.vit.systolic ?? "-"}/{open.vit.diastolic ?? "-"} <Badge tone={toneFor(open.vit.status)}>{open.vit.status}</Badge></p>}
          </div>
          {open.r.past_prescriptions.length > 0 && (<><h3 className="mt-3 text-sm font-semibold">Earlier prescriptions</h3><ul className="text-sm">{open.r.past_prescriptions.map((x) => <li key={x.code}>{x.date} · Dr. {x.doctor} · {x.diagnosis || "-"} · {x.items.join(", ")}{x.tests.length > 0 && ` · tests: ${x.tests.join(", ")}`}</li>)}</ul></>)}
          {open.r.reports.length > 0 && (<><h3 className="mt-3 text-sm font-semibold">Reports</h3><ul className="text-sm">{open.r.reports.slice(0, 5).map((x, i) => <li key={i}>{x.date} · {x.title} - {x.summary}</li>)}</ul></>)}
          {open.r.visits.length > 0 && (<><h3 className="mt-3 text-sm font-semibold">Visits with you</h3><ul className="text-sm">{open.r.visits.slice(0, 5).map((x, i) => <li key={i}>{x.date} {x.time} · {x.status}{x.reason && ` · ${x.reason}`}{x.notes && ` · ${x.notes}`}</li>)}</ul></>)}
          <p className="mt-3"><Link className="btn-primary" to={`/prescribe?patient=${open.uid}`}>Write prescription</Link></p>
        </Card>
      )}
    </>
  );
}
function FamilyHome({ nurse = false }) {
  const [patients, setPatients] = useState([]);
  const [open, setOpen] = useState(null);
  const { error, run } = useAsync();
  useEffect(() => { api("/family/patients").then(setPatients).catch(() => {}); }, []);
  const view = (p) => run(async () => {
    const vit = p.scopes.includes("vitals") ? await api(`/vitals/latest?patient_id=${p.patient_user_id}`).catch(() => null) : null;
    const alerts = p.scopes.includes("vitals") ? await api(`/vitals/alerts?patient_id=${p.patient_user_id}`).catch(() => []) : [];
    const s = await api(`/patients/${p.patient_user_id}/summary`).catch(() => null);
    setOpen({ p, vit, alerts, s });
  });
  return (
    <>
      <h1 className="text-xl font-bold">{nurse ? "Nurse station" : "Family dashboard"}</h1>
      {nurse && <p className="text-sm text-slate-600">Read-only view of patients who shared their summary, vitals or medicines with you. Every view is recorded in the audit trail. Documents and lab reports are never available to nurses.</p>}
      <Alert tone="error">{error}</Alert>
      <Card title="People who shared their health with you">
        {patients.length === 0 && <Empty>Ask your family member to add your email under My Health → Sharing & consent.</Empty>}
        <ul className="divide-y divide-slate-100 text-sm">{patients.map((p) => <li key={p.patient_user_id} className="flex items-center justify-between py-2"><span><b>{p.name}</b> · {p.scopes.join(", ")}{p.expires && ` · until ${p.expires}`}</span><button className="btn-ghost py-1" onClick={() => view(p)}>View</button></li>)}</ul>
      </Card>
      {open && (
        <Card title={open.p.name} action={<button className="btn-ghost py-1" onClick={() => setOpen(null)}>Close</button>}>
          {open.s && <p className="text-sm">Blood group {open.s.patient.blood_group || "—"} · Conditions: {open.s.patient.diseases?.map((d) => d.name).join(", ") || "none recorded"}</p>}
          {open.vit ? <p className="mt-2 text-sm">Latest vitals: HR {open.vit.heart_rate ?? "—"} · SpO₂ {open.vit.spo2 ?? "—"} · BP {open.vit.systolic ?? "—"}/{open.vit.diastolic ?? "—"} <Badge tone={toneFor(open.vit.status)}>{open.vit.status}</Badge></p> : <Empty>No vitals shared.</Empty>}
          {open.alerts.slice(0, 5).map((a) => <p key={a.id} className="text-sm"><Badge tone={toneFor(a.severity)}>{a.severity}</Badge> {a.message}</p>)}
        </Card>
      )}
    </>
  );
}