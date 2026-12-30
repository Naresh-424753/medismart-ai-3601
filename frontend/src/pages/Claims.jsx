// Insurance claims / pre-authorisation: patient builds + tracks a claim; hospital / admin desk reviews.
import { useEffect, useState } from "react";
import { api } from "../api.js";
import { useAuth } from "../auth.jsx";
import { Alert, Badge, Card, Empty, Field, Stat, useAsync } from "../components/ui.jsx";

const TONE = { draft: "muted", submitted: "info", under_review: "info", info_needed: "warn", approved: "good", partially_approved: "good", settled: "good", rejected: "bad", withdrawn: "muted" };
const NEXT = { submitted: ["under_review", "info_needed", "approved", "partially_approved", "rejected"], under_review: ["info_needed", "approved", "partially_approved", "rejected"], approved: ["settled"], partially_approved: ["settled"] };
const inr = (n) => `Rs ${Number(n || 0).toLocaleString("en-IN")}`;

function History({ c }) {
  return <ul className="mt-2 space-y-0.5 text-xs text-slate-500">{(c.history || []).map((h, i) => <li key={i}>{h.ts?.slice(0, 16).replace("T", " ")} · {h.status.replace(/_/g, " ")} · {h.by}{h.note ? `: ${h.note}` : ""}</li>)}</ul>;
}

function PatientClaims() {
  const [claims, setClaims] = useState([]);
  const [sum, setSum] = useState(null);
  const [bills, setBills] = useState([]);
  const [docs, setDocs] = useState([]);
  const [f, setF] = useState({ claim_type: "reimbursement", bill_id: "", insurer: "", policy_no: "", amount_claimed: "", diagnosis: "" });
  const [reply, setReply] = useState({});
  const [msg, setMsg] = useState("");
  const { busy, error, run } = useAsync();
  const load = () => { api("/claims").then(setClaims).catch(() => {}); api("/claims/summary").then(setSum).catch(() => {}); };
  useEffect(() => {
    load();
    api("/site/my-bills").then((r) => setBills(r.bills || [])).catch(() => {});
    api("/patients/me/documents").then(setDocs).catch(() => {});
  }, []);
  const create = (e) => { e.preventDefault(); run(async () => {
    const body = { ...f, bill_id: f.bill_id || null, amount_claimed: f.amount_claimed ? Number(f.amount_claimed) : null };
    await api("/claims", { method: "POST", body }); setMsg("Draft created. Attach documents, then submit."); load();
  }); };
  const act = (fn, ok) => run(async () => { await fn(); if (ok) setMsg(ok); load(); });
  return (
    <>
      <Alert tone="error">{error}</Alert><Alert tone="ok">{msg}</Alert>
      {sum && <div className="grid grid-cols-2 gap-2 md:grid-cols-4"><Stat label="Claims" value={sum.count} /><Stat label="Claimed" value={inr(sum.claimed)} /><Stat label="Approved" value={inr(sum.approved)} /><Stat label="Pending" value={sum.pending} /></div>}
      <Card title="New claim">
        <form onSubmit={create} className="grid gap-3 md:grid-cols-3">
          <Field label="Type"><select className="input" value={f.claim_type} onChange={(e) => setF({ ...f, claim_type: e.target.value })}><option value="reimbursement">Reimbursement</option><option value="cashless">Cashless</option><option value="pre_auth">Pre-authorisation</option></select></Field>
          <Field label="Bill (optional)"><select className="input" value={f.bill_id} onChange={(e) => setF({ ...f, bill_id: e.target.value })}><option value="">None</option>{bills.map((b) => <option key={b.id} value={b.id}>{b.hospital_name} · {inr(b.total)}</option>)}</select></Field>
          <Field label="Amount (Rs)"><input className="input" type="number" min="1" value={f.amount_claimed} onChange={(e) => setF({ ...f, amount_claimed: e.target.value })} placeholder="auto from bill" /></Field>
          <Field label="Insurer"><input className="input" value={f.insurer} onChange={(e) => setF({ ...f, insurer: e.target.value })} placeholder="from your insurance profile" /></Field>
          <Field label="Policy no."><input className="input" value={f.policy_no} onChange={(e) => setF({ ...f, policy_no: e.target.value })} /></Field>
          <Field label="Diagnosis"><input className="input" value={f.diagnosis} onChange={(e) => setF({ ...f, diagnosis: e.target.value })} /></Field>
          <div><button className="btn" disabled={busy}>Create draft</button></div>
        </form>
      </Card>
      <Card title="My claims">
        {claims.length === 0 && <Empty>No claims yet.</Empty>}
        {claims.map((c) => (
          <div key={c.id} className="mb-3 rounded-xl border border-slate-200 p-3 text-sm">
            <div className="flex items-center justify-between"><b>{c.claim_type.replace("_", " ")} · {inr(c.amount_claimed)}</b><Badge tone={TONE[c.status]}>{c.status.replace(/_/g, " ")}</Badge></div>
            <p className="text-slate-500">{c.insurer || "Insurer not set"} {c.policy_no && `· ${c.policy_no}`}{c.approved_amount != null && ` · approved ${inr(c.approved_amount)}`}</p>
            {c.remarks && <p className="mt-1 rounded bg-amber-50 p-1.5 text-amber-900">Insurer / hospital: {c.remarks}</p>}
            <p className="mt-1">Documents: {c.documents.length === 0 ? "none" : c.documents.map((d) => (
              <span key={d.id} className="mr-2 inline-flex items-center gap-1 rounded bg-slate-100 px-1.5">{d.title || "file"}{c.status === "draft" && <button aria-label="Remove" onClick={() => act(() => api(`/claims/${c.id}/documents/${d.id}`, { method: "DELETE" }))}>x</button>}</span>))}</p>
            {["draft", "info_needed"].includes(c.status) && (
              <select className="input mt-1 w-auto" value="" onChange={(e) => e.target.value && act(() => api(`/claims/${c.id}/documents`, { method: "POST", body: { document_id: e.target.value } }))}>
                <option value="">+ Attach a document</option>{docs.map((d) => <option key={d.id} value={d.id}>{d.title || d.id.slice(0, 8)}</option>)}
              </select>)}
            {c.status === "info_needed" && (
              <div className="mt-2 flex gap-2"><input className="input" placeholder="Your reply" value={reply[c.id] || ""} onChange={(e) => setReply({ ...reply, [c.id]: e.target.value })} /><button className="btn-ghost" onClick={() => act(() => api(`/claims/${c.id}/reply`, { method: "POST", body: { message: reply[c.id] || "" } }), "Reply sent.")}>Send</button></div>)}
            <div className="mt-2 flex gap-2">
              {c.status === "draft" && <button className="btn" disabled={busy} onClick={() => act(() => api(`/claims/${c.id}/submit`, { method: "POST" }), "Claim submitted.")}>Submit</button>}
              {["draft", "submitted", "under_review", "info_needed"].includes(c.status) && <button className="btn-ghost" onClick={() => confirm("Withdraw this claim?") && act(() => api(`/claims/${c.id}/withdraw`, { method: "POST" }))}>Withdraw</button>}
            </div>
            <History c={c} />
          </div>
        ))}
      </Card>
    </>
  );
}

function Desk() {
  const [rows, setRows] = useState([]);
  const [status, setStatus] = useState("");
  const [form, setForm] = useState({});
  const { busy, error, run } = useAsync();
  const load = () => api(`/claims/desk/list${status ? `?status=${status}` : ""}`).then(setRows).catch(() => {});
  useEffect(() => { load(); }, [status]);
  const move = (c, s) => run(async () => { const x = form[c.id] || {}; await api(`/claims/desk/${c.id}`, { method: "PATCH", body: { status: s, remarks: x.remarks || "", approved_amount: x.amount ? Number(x.amount) : null } }); load(); });
  return (
    <>
      <Alert tone="error">{error}</Alert>
      <Card title="Claims desk" action={<select className="input w-auto" value={status} onChange={(e) => setStatus(e.target.value)}><option value="">All</option>{Object.keys(TONE).filter((s) => s !== "draft").map((s) => <option key={s} value={s}>{s.replace(/_/g, " ")}</option>)}</select>}>
        {rows.length === 0 && <Empty>No claims.</Empty>}
        {rows.map((c) => (
          <div key={c.id} className="mb-3 rounded-xl border border-slate-200 p-3 text-sm">
            <div className="flex items-center justify-between"><b>{c.patient_name} · {inr(c.amount_claimed)}</b><Badge tone={TONE[c.status]}>{c.status.replace(/_/g, " ")}</Badge></div>
            <p className="text-slate-500">{c.claim_type.replace("_", " ")} · {c.insurer} {c.policy_no} · {c.documents.length} document(s){c.diagnosis && ` · ${c.diagnosis}`}</p>
            {NEXT[c.status] && (
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <input className="input w-48" placeholder="Remarks" value={form[c.id]?.remarks || ""} onChange={(e) => setForm({ ...form, [c.id]: { ...form[c.id], remarks: e.target.value } })} />
                <input className="input w-32" type="number" placeholder="Approved Rs" value={form[c.id]?.amount || ""} onChange={(e) => setForm({ ...form, [c.id]: { ...form[c.id], amount: e.target.value } })} />
                {NEXT[c.status].map((s) => <button key={s} className="btn-ghost" disabled={busy} onClick={() => move(c, s)}>{s.replace(/_/g, " ")}</button>)}
              </div>)}
            <History c={c} />
          </div>
        ))}
      </Card>
    </>
  );
}

export default function Claims() {
  const { user } = useAuth();
  return (<><h1 className="text-xl font-bold">Insurance claims</h1>{user.role === "patient" ? <PatientClaims /> : <Desk />}</>);
}