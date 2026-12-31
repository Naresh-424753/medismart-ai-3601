// Chronic care plan: daily checklist, readings with safety flags, AI coach (patient); assign + weekly summary (doctor).
import { useEffect, useState } from "react";
import { api } from "../api.js";
import { useAuth } from "../auth.jsx";
import { Alert, Badge, Card, Empty, Field, useAsync } from "../components/ui.jsx";

const VALUE_KINDS = ["vital_sugar", "vital_bp", "vital_peak"];

function Plan({ p, reload, setMsg }) {
  const [vals, setVals] = useState({});
  const [coach, setCoach] = useState("");
  const { busy, error, run } = useAsync();
  const check = (t, done) => run(async () => {
    const r = await api(`/careplan/${p.id}/checkin`, { method: "POST", body: { task_id: t.id, done, value: vals[t.id] || null } });
    if (r?.flag) setMsg(`${r.flag.level === "urgent" ? "URGENT: " : ""}${r.flag.message || "Please check this reading with your doctor."}`);
    reload();
  });
  return (
    <Card title={p.title} action={<Badge tone={p.adherence.pct >= 70 ? "good" : "warn"}>{p.adherence.pct}% this week</Badge>}>
      <Alert tone="error">{error}</Alert>
      {p.doctor_name && <p className="text-xs text-slate-500">Set by Dr. {p.doctor_name}{p.note ? `: ${p.note}` : ""}</p>}
      {p.goals?.length > 0 && <ul className="mb-2 list-disc pl-5 text-sm text-slate-600">{p.goals.map((g) => <li key={g}>{g}</li>)}</ul>}
      <ul className="divide-y divide-slate-100">
        {p.tasks.map((t) => (
          <li key={t.id} className="flex flex-wrap items-center gap-2 py-2 text-sm">
            <input type="checkbox" checked={t.done} disabled={busy} onChange={(e) => check(t, e.target.checked)} aria-label={t.title} />
            <span className={t.done ? "text-slate-400 line-through" : ""}>{t.title} <span className="text-xs text-slate-400">{t.times.join(", ")}</span></span>
            {VALUE_KINDS.includes(t.kind) && (
              <span className="ml-auto flex items-center gap-1">
                <input className="input w-28" placeholder={t.kind === "vital_bp" ? "120/80" : "value"} value={vals[t.id] ?? t.value ?? ""} onChange={(e) => setVals({ ...vals, [t.id]: e.target.value })} />
                <button className="btn-ghost" disabled={busy || !vals[t.id]} onClick={() => check(t, true)}>Save</button>
              </span>
            )}
          </li>
        ))}
      </ul>
      <div className="mt-3 flex flex-wrap gap-2">
        <button className="btn-ghost" onClick={() => run(async () => setCoach((await api(`/careplan/${p.id}/coach`)).coach))}>AI coach tips</button>
        <button className="btn-ghost" onClick={() => confirm("Stop this plan?") && run(async () => { await api(`/careplan/${p.id}`, { method: "DELETE" }); reload(); })}>Stop plan</button>
      </div>
      {coach && <p className="mt-2 rounded-lg bg-sky-50 p-2 text-sm text-sky-900">{coach}</p>}
    </Card>
  );
}

function PatientPlans() {
  const [plans, setPlans] = useState([]);
  const [tpl, setTpl] = useState([]);
  const [msg, setMsg] = useState("");
  const { error, run } = useAsync();
  const load = () => api("/careplan").then(setPlans).catch(() => {});
  useEffect(() => { load(); api("/careplan/templates").then(setTpl).catch(() => {}); }, []);
  return (
    <>
      <Alert tone="error">{error}</Alert><Alert tone="warn">{msg}</Alert>
      <p className="text-xs text-slate-500">Reminders and tips only. Never change medicines on your own. In an emergency call 112 / 108.</p>
      {plans.length === 0 && <Card><Empty>No active plan. Start one below, or your doctor can assign one.</Empty></Card>}
      {plans.map((p) => <Plan key={p.id} p={p} reload={load} setMsg={setMsg} />)}
      <Card title="Start a plan">
        <div className="flex flex-wrap gap-2">
          {tpl.map((t) => <button key={t.condition} className="btn-ghost" onClick={() => run(async () => { await api("/careplan", { method: "POST", body: { condition: t.condition } }); load(); })}>{t.title}</button>)}
        </div>
      </Card>
    </>
  );
}

function DoctorPlans() {
  const [pts, setPts] = useState([]);
  const [pid, setPid] = useState("");
  const [tpl, setTpl] = useState([]);
  const [cond, setCond] = useState("diabetes");
  const [note, setNote] = useState("");
  const [sum, setSum] = useState([]);
  const [msg, setMsg] = useState("");
  const { busy, error, run } = useAsync();
  useEffect(() => {
    api("/doctor/patients").then((p) => { setPts(p); if (p[0]) setPid(p[0].user_id); }).catch(() => {});
    api("/careplan/templates").catch(() => []);
  }, []);
  useEffect(() => { if (pid) api(`/careplan/patient/${pid}/summary`).then(setSum).catch(() => setSum([])); }, [pid]);
  const assign = () => run(async () => { await api("/careplan/assign", { method: "POST", body: { patient_user_id: pid, condition: cond, note } }); setMsg("Plan assigned. The patient was notified."); setNote(""); setSum(await api(`/careplan/patient/${pid}/summary`)); });
  return (
    <>
      <Alert tone="error">{error}</Alert><Alert tone="ok">{msg}</Alert>
      <Card title="Assign a care plan">
        <div className="grid gap-3 md:grid-cols-4">
          <Field label="Patient"><select className="input" value={pid} onChange={(e) => setPid(e.target.value)}>{pts.map((p) => <option key={p.user_id} value={p.user_id}>{p.name}</option>)}</select></Field>
          <Field label="Condition"><select className="input" value={cond} onChange={(e) => setCond(e.target.value)}><option value="diabetes">Diabetes</option><option value="hypertension">Hypertension</option><option value="asthma">Asthma</option></select></Field>
          <Field label="Note"><input className="input" value={note} onChange={(e) => setNote(e.target.value)} /></Field>
          <div className="flex items-end"><button className="btn" disabled={busy || !pid} onClick={assign}>Assign</button></div>
        </div>
      </Card>
      <Card title="Weekly summary">
        {sum.length === 0 && <Empty>No active plans for this patient.</Empty>}
        {sum.map((s) => (
          <div key={s.plan_id} className="mb-3 border-b border-slate-100 pb-3 text-sm last:border-0">
            <div className="flex items-center justify-between"><b>{s.title}</b><Badge tone={s.adherence_pct >= 70 ? "good" : "warn"}>{s.adherence_pct}% adherence</Badge></div>
            {s.flagged.length > 0 && <p className="mt-1 text-red-700">Flagged: {s.flagged.map((f) => `${f.date} ${f.value} (${f.level})`).join("; ")}</p>}
            {s.readings.length > 0 && <p className="mt-1 text-slate-600">Recent: {s.readings.slice(0, 8).map((r) => `${r.date.slice(5)} ${r.value}`).join(" · ")}</p>}
          </div>
        ))}
      </Card>
    </>
  );
}

export default function CarePlan() {
  const { user } = useAuth();
  return (<><h1 className="text-xl font-bold">Chronic care plan</h1>{user.role === "doctor" ? <DoctorPlans /> : <PatientPlans />}</>);
}