// Laboratory desk: dashboard, requests + sample tracking + results + approval, billing, test list and rates, reagent stock.
import { useEffect, useState } from "react";
import { api } from "../api.js";
import { useAuth } from "../auth.jsx";
import { Alert, Badge, Card, Empty, Field, Stat, useAsync } from "../components/ui.jsx";

const inr = (n) => `₹${Number(n || 0).toLocaleString("en-IN")}`;
const STATUS_TONE = { booked: "muted", recollect: "bad", sample_collected: "info", processing: "info", awaiting_approval: "warn", completed: "good" };
const STATUS_LABEL = { booked: "Requested", recollect: "Re-collect sample", sample_collected: "Sample taken", processing: "Testing", awaiting_approval: "Awaiting approval", completed: "Report ready" };
const isOut = (v, f) => v !== "" && v != null && !Number.isNaN(Number(v)) && (Number(v) < f.low || Number(v) > f.high);

function Row({ b }) {
  return (
    <span>
      <b>{b.patient_name}</b> · {b.patient_health_id || "no ID"} · {b.patient_age ?? "?"} yrs · {b.patient_sex || "?"}
      {b.ordered_by && <> · Dr. {b.ordered_by.name}</>}
      <span className="block text-slate-500">{b.tests.map((t) => t.name).join(", ")}{b.clinical_note && ` · ${b.clinical_note}`}</span>
    </span>
  );
}

function Findings({ result }) {
  if (!result) return null;
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="text-xs text-slate-500"><tr><th className="py-1 pr-3">Test</th><th className="pr-3">Result</th><th className="pr-3">Normal range</th><th>Flag</th></tr></thead>
        <tbody>
          {result.findings.map((f) => (
            <tr key={f.key} className={f.status !== "normal" ? "font-semibold text-red-600" : ""}>
              <td className="py-0.5 pr-3">{f.test}</td><td className="pr-3">{f.value} {f.unit}</td><td className="pr-3">{f.low} - {f.high}</td><td>{f.status === "normal" ? "normal" : `${f.status.toUpperCase()}${f.severity === "critical" ? " (CRITICAL)" : ""}`}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {result.notes && <p className="mt-1 text-xs text-slate-500">Notes: {result.notes}</p>}
    </div>
  );
}

function ResultForm({ b, onDone, run }) {
  const [det, setDet] = useState(null);
  const [vals, setVals] = useState({});
  const [code, setCode] = useState("");
  const [notes, setNotes] = useState("");
  const [file, setFile] = useState(null);
  useEffect(() => { api(`/lab/requests/${b.id}`).then(setDet).catch(() => {}); }, [b.id]);
  if (!det) return <p className="text-sm text-slate-500">Loading form...</p>;
  const submit = () => run(async () => {
    const values = Object.fromEntries(Object.entries(vals).filter(([, v]) => v !== "").map(([k, v]) => [k, Number(v)]));
    if (file) { const fd = new FormData(); fd.append("file", file); await api(`/lab/requests/${b.id}/attachment`, { method: "POST", form: fd }); }
    await api(`/lab/requests/${b.id}/result`, { method: "POST", body: { barcode: code, values, notes } });
    onDone();
  });
  return (
    <div className="space-y-3 rounded-lg bg-slate-50 p-3">
      <Field label="Scan / type the tube barcode (must match this patient's sample)"><input className="input font-mono" value={code} onChange={(e) => setCode(e.target.value)} placeholder={b.barcode ? "e.g. " + b.barcode.slice(0, 4) + "..." : ""} /></Field>
      <div className="grid gap-2 md:grid-cols-2">
        {det.form.map((f) => (
          <label key={f.key} className="block text-sm">
            <span className="label">{f.name} ({f.unit}) <span className="text-slate-400">normal {f.low} - {f.high}</span></span>
            <input className={`input ${isOut(vals[f.key], f) ? "border-red-500 bg-red-50 font-semibold text-red-700" : ""}`} type="number" step="any" value={vals[f.key] ?? ""} onChange={(e) => setVals({ ...vals, [f.key]: e.target.value })} />
            {isOut(vals[f.key], f) && <span className="text-xs text-red-600">Outside the normal range</span>}
          </label>
        ))}
      </div>
      <Field label="Notes (optional)"><input className="input" value={notes} onChange={(e) => setNotes(e.target.value)} /></Field>
      <Field label="Machine report (PDF / image, optional)"><input type="file" accept=".pdf,.png,.jpg,.jpeg" onChange={(e) => setFile(e.target.files?.[0] || null)} /></Field>
      <div className="flex gap-2"><button className="btn-primary" onClick={submit} disabled={!code}>Save result for approval</button><button className="btn-ghost" onClick={onDone}>Cancel</button></div>
    </div>
  );
}

function Requests() {
  const [rows, setRows] = useState([]);
  const [filter, setFilter] = useState("active");
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(null); // { id, mode }
  const [scan, setScan] = useState({});
  const [why, setWhy] = useState({});
  const [detail, setDetail] = useState({});
  const { busy, error, run } = useAsync();
  const load = () => api(`/lab/requests?status=${filter === "all" ? "" : filter}${q ? `&q=${encodeURIComponent(q)}` : ""}`).then(setRows).catch(() => {});
  useEffect(() => { load(); const t = setInterval(load, 20000); return () => clearInterval(t); }, [filter, q]);
  const act = (fn) => run(async () => { await fn(); setOpen(null); load(); });
  const post = (id, what, body) => api(`/lab/requests/${id}/${what}`, { method: "POST", body });
  const showResult = (id) => run(async () => setDetail({ ...detail, [id]: await api(`/lab/requests/${id}`) }));
  return (
    <Card title="Test requests & samples">
      <Alert tone="error">{error}</Alert>
      <div className="mb-3 flex flex-wrap gap-2">
        <select className="input w-auto" value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="active">Active</option><option value="booked">Requested</option><option value="sample_collected">Sample taken</option><option value="processing">Testing</option>
          <option value="awaiting_approval">Awaiting approval</option><option value="recollect">Re-collect</option><option value="completed">Completed</option><option value="all">All</option>
        </select>
        <input className="input w-56" placeholder="Search name, health ID or barcode" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {rows.length === 0 && <Empty>No requests.</Empty>}
      <ul className="divide-y divide-slate-100 text-sm">
        {rows.map((b) => (
          <li key={b.id} className={`space-y-2 py-3 ${b.has_critical ? "bg-red-50" : ""}`}>
            <div className="flex flex-wrap items-start justify-between gap-2">
              <Row b={b} />
              <span className="flex flex-wrap items-center gap-2">
                {b.priority === "urgent" && <Badge tone="bad">URGENT</Badge>}
                {b.has_critical && <Badge tone="bad">CRITICAL VALUE</Badge>}
                <Badge tone={STATUS_TONE[b.status]}>{STATUS_LABEL[b.status] || b.status}</Badge>
                {b.payment?.status === "paid" ? <Badge tone="good">paid</Badge> : <Badge tone="warn">payment pending</Badge>}
              </span>
            </div>
            {b.barcode && <p className="font-mono text-xs">Sample ID: <b>{b.barcode}</b>{b.recollect_count > 0 && ` · re-collected ${b.recollect_count}x`}</p>}
            {b.reject_reason && b.status === "recollect" && <p className="text-xs text-red-600">Previous sample rejected: {b.reject_reason}</p>}
            <div className="flex flex-wrap items-center gap-2">
              {["booked", "recollect"].includes(b.status) && <button className="btn-primary py-1" disabled={busy} onClick={() => act(() => post(b.id, "collect"))}>{b.status === "recollect" ? "Collect fresh sample" : "Sample collected"}</button>}
              {b.status === "sample_collected" && (
                <>
                  <input className="input w-44 font-mono" placeholder="Scan barcode" value={scan[b.id] || ""} onChange={(e) => setScan({ ...scan, [b.id]: e.target.value })} />
                  <button className="btn-primary py-1" disabled={busy || !scan[b.id]} onClick={() => act(() => post(b.id, "start", { barcode: scan[b.id] }))}>Start testing</button>
                </>
              )}
              {["sample_collected", "processing"].includes(b.status) && (
                <>
                  <input className="input w-44" placeholder="Reject reason" value={why[b.id] || ""} onChange={(e) => setWhy({ ...why, [b.id]: e.target.value })} />
                  <button className="btn-ghost py-1" disabled={busy || (why[b.id] || "").length < 3} onClick={() => act(() => post(b.id, "reject-sample", { reason: why[b.id] }))}>Sample spoiled: re-collect</button>
                </>
              )}
              {b.status === "processing" && <button className="btn-primary py-1" onClick={() => setOpen({ id: b.id, mode: "result" })}>Enter results</button>}
              {["awaiting_approval", "completed"].includes(b.status) && <button className="btn-ghost py-1" onClick={() => showResult(b.id)}>View result</button>}
              {b.status === "awaiting_approval" && <button className="btn-primary py-1" disabled={busy} onClick={() => act(() => post(b.id, "approve", { remarks: "" }))}>Approve & release</button>}
              {b.status === "awaiting_approval" && <button className="btn-ghost py-1" disabled={busy} onClick={() => { const r = prompt("Why is it being sent back?"); if (r && r.length > 2) act(() => post(b.id, "return", { reason: r })); }}>Send back</button>}
            </div>
            {b.status === "completed" && <p className="text-xs text-slate-500">Approved by {b.verified_by}{b.self_approved && " (self-approved: only authorised person)"}</p>}
            {open?.id === b.id && open.mode === "result" && <ResultForm b={b} run={run} onDone={() => { setOpen(null); load(); }} />}
            {detail[b.id]?.result && <Findings result={detail[b.id].result} />}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Dashboard({ go }) {
  const [d, setD] = useState(null);
  useEffect(() => { const l = () => api("/lab/dashboard").then(setD).catch(() => {}); l(); const t = setInterval(l, 20000); return () => clearInterval(t); }, []);
  if (!d) return <Empty>Loading...</Empty>;
  return (
    <>
      <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
        <Stat label="Today's requests" value={d.today_requests} sub={`${d.today_tests} tests`} />
        <Stat label="Pending" value={d.pending} sub={`${d.awaiting_approval} awaiting approval`} />
        <Stat label="Completed today" value={d.completed_today} />
        <Stat label="Payments pending" value={inr(d.pending_amount)} />
      </div>
      <Card title="Urgent first" action={<button className="text-sm text-brand-700" onClick={() => go("requests")}>Open requests</button>}>
        {d.urgent.length === 0 && <Empty>No urgent tests.</Empty>}
        <ul className="divide-y divide-slate-100 text-sm">{d.urgent.map((b) => <li key={b.id} className="flex flex-wrap items-center justify-between gap-2 py-2"><Row b={b} /><span className="flex gap-2">{b.has_critical && <Badge tone="bad">CRITICAL</Badge>}<Badge tone="bad">URGENT</Badge><Badge tone={STATUS_TONE[b.status]}>{STATUS_LABEL[b.status]}</Badge></span></li>)}</ul>
      </Card>
      {(d.stock_alerts.low > 0 || d.stock_alerts.expiring > 0 || d.stock_alerts.expired > 0) && (
        <Alert tone="warn">Stock: {d.stock_alerts.expired} expired, {d.stock_alerts.expiring} expiring within 30 days, {d.stock_alerts.low} low. <button className="underline" onClick={() => go("stock")}>Open stock</button></Alert>
      )}
    </>
  );
}

function Billing() {
  const [d, setD] = useState(null);
  const [f, setF] = useState("");
  const [method, setMethod] = useState("cash");
  const { error, run } = useAsync();
  const load = () => api(`/lab/billing${f ? `?status=${f}` : ""}`).then(setD).catch(() => {});
  useEffect(() => { load(); }, [f]);
  const pay = (id, status) => run(async () => { await api(`/lab/requests/${id}/payment`, { method: "POST", body: { status, method } }); load(); });
  if (!d) return <Empty>Loading...</Empty>;
  return (
    <Card title="Bills & payments" action={<span className="flex gap-2"><select className="input w-auto" value={method} onChange={(e) => setMethod(e.target.value)}><option value="cash">Cash</option><option value="upi">UPI</option><option value="card">Card</option></select><select className="input w-auto" value={f} onChange={(e) => setF(e.target.value)}><option value="">All</option><option value="pending">Pending</option><option value="paid">Paid</option></select></span>}>
      <Alert tone="error">{error}</Alert>
      <div className="mb-3 grid grid-cols-2 gap-4"><Stat label="Pending amount" value={inr(d.pending_amount)} /><Stat label="Collected today" value={inr(d.collected_today)} /></div>
      {d.rows.length === 0 && <Empty>No bills.</Empty>}
      <ul className="divide-y divide-slate-100 text-sm">
        {d.rows.map((r) => (
          <li key={r.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
            <span><b>{r.patient_name}</b> · {r.date}<span className="block text-slate-500">{r.tests.map((t) => `${t.name}${t.price != null ? ` ${inr(t.price)}` : ""}`).join(", ")}{r.home_collection && ` · home collection ${inr(d.home_collection_fee)}`}</span></span>
            <span className="flex items-center gap-2"><b>{inr(r.total)}</b>{r.payment.status === "paid" ? <><Badge tone="good">paid {r.payment.method}</Badge><button className="btn-ghost py-1" onClick={() => pay(r.id, "pending")}>Undo</button></> : <><Badge tone="warn">pending</Badge><button className="btn-primary py-1" onClick={() => pay(r.id, "paid")}>Mark paid</button></>}</span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Tests() {
  const [rows, setRows] = useState([]);
  const [n, setN] = useState({ name: "", price: "", type: "blood", sample_type: "Blood", tat_hours: 24 });
  const [price, setPrice] = useState({});
  const { error, run } = useAsync();
  const load = () => api("/lab/tests").then(setRows).catch(() => {});
  useEffect(() => { load(); }, []);
  const patch = (id, body) => run(async () => { await api(`/lab/tests/${id}`, { method: "PATCH", body }); load(); });
  return (
    <>
      <Alert tone="error">{error}</Alert>
      <Card title="Add a test">
        <form className="grid gap-3 md:grid-cols-5" onSubmit={(e) => { e.preventDefault(); run(async () => { await api("/lab/tests", { method: "POST", body: { ...n, price: Number(n.price), tat_hours: Number(n.tat_hours) } }); setN({ ...n, name: "", price: "" }); load(); }); }}>
          <div className="md:col-span-2"><Field label="Test name"><input className="input" required value={n.name} onChange={(e) => setN({ ...n, name: e.target.value })} /></Field></div>
          <Field label="Rate (₹)"><input className="input" type="number" min="0" required value={n.price} onChange={(e) => setN({ ...n, price: e.target.value })} /></Field>
          <Field label="Sample"><input className="input" value={n.sample_type} onChange={(e) => setN({ ...n, sample_type: e.target.value })} /></Field>
          <div className="flex items-end"><button className="btn-primary">Add test</button></div>
        </form>
      </Card>
      <Card title="Test list & rates">
        <ul className="divide-y divide-slate-100 text-sm">
          {rows.map((t) => (
            <li key={t.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <span className={t.active ? "" : "text-slate-400 line-through"}><b>{t.name}</b> · {t.sample_type} · report in {t.tat_hours} h</span>
              <span className="flex items-center gap-2">
                <input className="input w-24" type="number" min="0" value={price[t.id] ?? t.price} onChange={(e) => setPrice({ ...price, [t.id]: e.target.value })} />
                <button className="btn-ghost py-1" disabled={price[t.id] == null || Number(price[t.id]) === t.price} onClick={() => patch(t.id, { price: Number(price[t.id]) }).then(() => setPrice({ ...price, [t.id]: undefined }))}>Save rate</button>
                <button className="btn-ghost py-1" onClick={() => patch(t.id, { active: !t.active })}>{t.active ? "Hide" : "Show"}</button>
              </span>
            </li>
          ))}
        </ul>
        <p className="mt-2 text-xs text-slate-500">A rate change applies to new bookings only. Old bills keep the rate they were booked at.</p>
      </Card>
    </>
  );
}

function Stock() {
  const [d, setD] = useState(null);
  const [n, setN] = useState({ name: "", kind: "kit", lot_no: "", quantity: "", unit: "pcs", min_qty: "", expiry: "" });
  const [delta, setDelta] = useState({});
  const { error, run } = useAsync();
  const load = () => api("/lab/stock").then(setD).catch(() => {});
  useEffect(() => { load(); }, []);
  const add = (e) => { e.preventDefault(); run(async () => { await api("/lab/stock", { method: "POST", body: { ...n, quantity: Number(n.quantity), min_qty: Number(n.min_qty || 0), expiry: n.expiry || null } }); setN({ ...n, name: "", lot_no: "", quantity: "", expiry: "" }); load(); }); };
  const adj = (id, sign) => run(async () => { await api(`/lab/stock/${id}`, { method: "PATCH", body: { delta: sign * Number(delta[id] || 0) } }); setDelta({ ...delta, [id]: "" }); load(); });
  return (
    <>
      <Alert tone="error">{error}</Alert>
      {d && (d.expired.length > 0 || d.expiring.length > 0 || d.low.length > 0) && <Alert tone="warn">{d.expired.length} expired · {d.expiring.length} expiring within 30 days · {d.low.length} low stock</Alert>}
      <Card title="Add kit / chemical">
        <form className="grid gap-3 md:grid-cols-4" onSubmit={add}>
          <Field label="Name"><input className="input" required value={n.name} onChange={(e) => setN({ ...n, name: e.target.value })} /></Field>
          <Field label="Type"><select className="input" value={n.kind} onChange={(e) => setN({ ...n, kind: e.target.value })}><option value="kit">Kit</option><option value="chemical">Chemical</option><option value="consumable">Consumable</option></select></Field>
          <Field label="Lot / batch no."><input className="input" value={n.lot_no} onChange={(e) => setN({ ...n, lot_no: e.target.value })} /></Field>
          <Field label="Expiry date"><input className="input" type="date" value={n.expiry} onChange={(e) => setN({ ...n, expiry: e.target.value })} /></Field>
          <Field label="Quantity"><input className="input" type="number" min="0" step="any" required value={n.quantity} onChange={(e) => setN({ ...n, quantity: e.target.value })} /></Field>
          <Field label="Unit"><input className="input" value={n.unit} onChange={(e) => setN({ ...n, unit: e.target.value })} /></Field>
          <Field label="Alert when at or below"><input className="input" type="number" min="0" step="any" value={n.min_qty} onChange={(e) => setN({ ...n, min_qty: e.target.value })} /></Field>
          <div className="flex items-end"><button className="btn-primary">Add</button></div>
        </form>
      </Card>
      <Card title="Stock">
        {d?.items.length === 0 && <Empty>No stock added yet.</Empty>}
        <ul className="divide-y divide-slate-100 text-sm">
          {d?.items.map((i) => (
            <li key={i.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <span><b>{i.name}</b> ({i.kind}){i.lot_no && ` · lot ${i.lot_no}`} · {i.quantity} {i.unit}{i.expiry && ` · exp ${i.expiry}`} {i.expired && <Badge tone="bad">EXPIRED</Badge>} {!i.expired && i.expiring && <Badge tone="warn">expires soon</Badge>} {i.low && !i.expired && <Badge tone="warn">low</Badge>}</span>
              <span className="flex items-center gap-1">
                <input className="input w-20" type="number" min="0" step="any" placeholder="qty" value={delta[i.id] ?? ""} onChange={(e) => setDelta({ ...delta, [i.id]: e.target.value })} />
                <button className="btn-ghost py-1" disabled={!delta[i.id]} onClick={() => adj(i.id, 1)}>+ Received</button>
                <button className="btn-ghost py-1" disabled={!delta[i.id]} onClick={() => adj(i.id, -1)}>- Used</button>
                <button className="btn-ghost py-1" onClick={() => confirm(`Remove ${i.name}?`) && run(async () => { await api(`/lab/stock/${i.id}`, { method: "DELETE" }); load(); })}>Remove</button>
              </span>
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}

const TABS = [["dashboard", "Dashboard"], ["requests", "Requests & samples"], ["billing", "Billing"], ["tests", "Tests & rates"], ["stock", "Stock"]];

export default function LabDesk() {
  const { user } = useAuth();
  const [tab, setTab] = useState(() => { try { return sessionStorage.getItem("lab_tab") || "dashboard"; } catch { return "dashboard"; } });
  const go = (t) => { setTab(t); try { sessionStorage.setItem("lab_tab", t); } catch { /* ignore */ } };
  return (
    <>
      <h1 className="text-xl font-bold">Laboratory</h1>
      {user.approved === false && <Alert tone="warn">Your account is awaiting admin verification.</Alert>}
      <div className="flex flex-wrap gap-2" role="tablist">
        {TABS.map(([k, l]) => <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "btn-primary py-1" : "btn-ghost py-1"} onClick={() => go(k)}>{l}</button>)}
      </div>
      {tab === "dashboard" && <Dashboard go={go} />}
      {tab === "requests" && <Requests />}
      {tab === "billing" && <Billing />}
      {tab === "tests" && <Tests />}
      {tab === "stock" && <Stock />}
    </>
  );
}