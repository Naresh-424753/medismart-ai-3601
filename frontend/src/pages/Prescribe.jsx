import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { api, download } from "../api.js";
import { Alert, Badge, Card, Empty, Field, textToList, useAsync } from "../components/ui.jsx";

const blank = { name: "", dose: "", times: "08:00, 20:00", duration_days: 5, instructions: "" };
export default function Prescribe() {
  const [sp] = useSearchParams();
  const [patients, setPatients] = useState([]);
  const [pid, setPid] = useState(sp.get("patient") || "");
  const [dx, setDx] = useState("");
  const [items, setItems] = useState([{ ...blank }]);
  const [notes, setNotes] = useState("");
  const [tests, setTests] = useState("");
  const [nextVisit, setNextVisit] = useState("");
  const [cat, setCat] = useState([]);
  const [labIds, setLabIds] = useState([]);
  const [labPri, setLabPri] = useState("routine");
  const [sent, setSent] = useState("");
  const [made, setMade] = useState(null);
  const [past, setPast] = useState([]);
  const { busy, error, run } = useAsync();
  const load = () => api("/prescriptions").then(setPast).catch(() => {});
  useEffect(() => { api("/doctor/patients").then(setPatients).catch(() => {}); load(); api("/labs/catalog").then((c) => setCat(c.tests || c)).catch(() => {}); }, []);
  const set = (i, k, v) => setItems(items.map((x, j) => (j === i ? { ...x, [k]: v } : x)));
  const submit = (e) => {
    e.preventDefault();
    run(async () => {
      const body = { patient_user_id: pid, diagnosis: dx, notes, tests: textToList(tests), next_visit: nextVisit || null, lab_test_ids: labIds, lab_priority: labPri, items: items.map((x) => ({ ...x, times: textToList(x.times), duration_days: +x.duration_days })) };
      setMade(await api("/prescriptions", { method: "POST", body })); setItems([{ ...blank }]); setDx(""); setNotes(""); setTests(""); setNextVisit(""); setLabIds([]); setLabPri("routine"); load();
    });
  };
  return (
    <>
      <h1 className="text-xl font-bold">Digital prescription</h1>
      <Alert tone="error">{error}</Alert>
      {made && <Alert tone="ok">Prescription <b>{made.code}</b> issued; the patient was notified and pharmacies can verify this code. {made.warnings.length > 0 && `Warnings: ${made.warnings.join(" | ")}`} <button className="underline" onClick={() => download(`/prescriptions/${made.id}/pdf`, `prescription-${made.code}.pdf`).catch((e) => alert(e.message))}>Download PDF</button></Alert>}
      <Card title="New prescription">
        <form onSubmit={submit} className="space-y-3">
          <div className="grid gap-3 md:grid-cols-2">
            <Field label="Patient (must have an appointment with you)"><select className="input" required value={pid} onChange={(e) => setPid(e.target.value)}><option value="">Choose…</option>{patients.map((p) => <option key={p.user_id} value={p.user_id}>{p.name}</option>)}</select></Field>
            <Field label="Diagnosis"><input className="input" value={dx} onChange={(e) => setDx(e.target.value)} /></Field>
          </div>
          {items.map((it, i) => (
            <div key={i} className="grid gap-2 rounded-lg bg-slate-50 p-3 md:grid-cols-5">
              <input className="input" placeholder="Medicine" required value={it.name} onChange={(e) => set(i, "name", e.target.value)} />
              <input className="input" placeholder="Dose (500 mg)" value={it.dose} onChange={(e) => set(i, "dose", e.target.value)} />
              <input className="input" placeholder="Times HH:MM, …" value={it.times} onChange={(e) => set(i, "times", e.target.value)} />
              <input className="input" type="number" min="1" placeholder="Days" value={it.duration_days} onChange={(e) => set(i, "duration_days", e.target.value)} />
              <div className="flex gap-2"><input className="input" placeholder="Instructions" value={it.instructions} onChange={(e) => set(i, "instructions", e.target.value)} />{items.length > 1 && <button type="button" className="btn-ghost" onClick={() => setItems(items.filter((_, j) => j !== i))}>✕</button>}</div>
            </div>
          ))}
          <button type="button" className="btn-ghost" onClick={() => setItems([...items, { ...blank }])}>+ Add medicine</button>
          <Field label="Advice / notes"><textarea className="input h-16" value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
          <div className="grid gap-3 md:grid-cols-2">
            <Field label="Tests to do (comma separated, e.g. CBC, Blood sugar)"><input className="input" value={tests} onChange={(e) => setTests(e.target.value)} /></Field>
            <Field label="Next visit date"><input className="input" type="date" value={nextVisit} onChange={(e) => setNextVisit(e.target.value)} /></Field>
          </div>
          {cat.length > 0 && (
            <div className="rounded-lg border border-slate-200 p-3">
              <p className="label">Send lab request directly to the lab (optional)</p>
              <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
                {cat.map((t) => <label key={t.id} className="flex items-center gap-1"><input type="checkbox" checked={labIds.includes(t.id)} onChange={(e) => setLabIds(e.target.checked ? [...labIds, t.id] : labIds.filter((x) => x !== t.id))} />{t.name}</label>)}
              </div>
              {labIds.length > 0 && <select className="input mt-2 w-auto" value={labPri} onChange={(e) => setLabPri(e.target.value)}><option value="routine">Routine</option><option value="urgent">Urgent</option></select>}
            </div>
          )}
          <button className="btn-primary" disabled={busy || !pid}>Issue prescription</button>
        </form>
      </Card>
      <Alert tone="ok">{sent}</Alert>
      <Card title="Issued prescriptions">
        {past.length === 0 && <Empty>None yet.</Empty>}
        <ul className="divide-y divide-slate-100 text-sm">{past.map((p) => <li key={p.id} className="py-2"><b>{p.code}</b> · {p.created_at.slice(0, 10)} · {p.diagnosis || "—"} · {p.items.map((i) => i.name).join(", ")} {p.imported && <Badge tone="good">patient added to schedule</Badge>} <button className="text-brand-700 underline" onClick={() => download(`/prescriptions/${p.id}/pdf`, `prescription-${p.code}.pdf`).catch((e) => alert(e.message))}>PDF</button> · <button className="text-brand-700 underline" onClick={() => run(async () => { await api(`/prescriptions/${p.id}/send`, { method: "POST" }); setSent(`Prescription ${p.code} sent to the patient.`); })}>Send to patient</button>{p.tests?.length > 0 && <span className="text-slate-500"> · tests: {p.tests.join(", ")}</span>}{p.next_visit && <span className="text-slate-500"> · next visit {p.next_visit}</span>}</li>)}</ul>
      </Card>
    </>
  );
}