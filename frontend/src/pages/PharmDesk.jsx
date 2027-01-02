// Pharmacist desk: dashboard, prescriptions + dispensing, stock, billing, reports, online orders. Also exports the doctor's substitute-approval inbox.
import { useEffect, useState } from "react";
import { api, download } from "../api.js";
import { useAuth } from "../auth.jsx";
import { Alert, Badge, Card, Empty, Field, Stat, isoToday, useAsync } from "../components/ui.jsx";
import { PharmacistHome } from "./Portals.jsx";

const inr = (n) => `₹${Number(n || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
const ST = { pending: ["warn", "Pending"], ready: ["info", "Ready"], partial: ["warn", "Partly given"], dispensed: ["good", "Given"] };
const SCHED = ["none", "H", "H1", "X"];

// ---------- doctor side ----------
export function SubstitutionInbox() {
  const [rows, setRows] = useState([]);
  const { error, run } = useAsync();
  const load = () => api("/pharm/substitutions").then(setRows).catch(() => {});
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, []);
  if (rows.length === 0) return null;
  const decide = (id, approve) => run(async () => { await api(`/pharm/substitutions/${id}/decide`, { method: "POST", body: { approve, note: "" } }); load(); });
  return (
    <Card title="Pharmacy asks: substitute medicine">
      <Alert tone="error">{error}</Alert>
      <ul className="divide-y divide-slate-100 text-sm">
        {rows.map((s) => (
          <li key={s.id} className="space-y-1 py-2">
            <p><b>{s.patient_name}</b>: give <b>{s.name}</b> {s.strength} instead of <b>{s.original}</b></p>
            <p className="text-xs text-slate-500">Reason: {s.reason}</p>
            {s.allergy_flags.length > 0 && <p className="text-xs font-semibold text-red-600">Allergy: {s.allergy_flags.join(" ")}</p>}
            <div className="flex gap-2"><button className="btn-primary py-1" onClick={() => decide(s.id, true)}>Approve</button><button className="btn-ghost py-1" onClick={() => decide(s.id, false)}>Deny</button></div>
          </li>
        ))}
      </ul>
    </Card>
  );
}

// ---------- dashboard ----------
function Dashboard({ go }) {
  const [d, setD] = useState(null);
  useEffect(() => { const l = () => api("/pharm/dashboard").then(setD).catch(() => {}); l(); const t = setInterval(l, 30000); return () => clearInterval(t); }, []);
  if (!d) return <Empty>Loading...</Empty>;
  return (
    <>
      <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
        <Stat label="New prescriptions today" value={d.new_today} />
        <Stat label="Pending" value={d.pending} sub={`${d.partial} partly given`} />
        <Stat label="Given today" value={d.dispensed_today} />
        <Stat label="Sales today" value={inr(d.sales_today)} sub={`${d.bills_today} bills`} />
      </div>
      {d.substitutions_waiting > 0 && <Alert tone="info">{d.substitutions_waiting} substitute request(s) waiting for the doctor.</Alert>}
      {d.expired.length > 0 && <Alert tone="error">{d.expired.length} expired batch(es) still on the shelf. Write them off under Stock.</Alert>}
      <div className="grid gap-4 md:grid-cols-2">
        <Card title="Low stock" action={<button className="text-sm text-brand-700" onClick={() => go("stock")}>Open stock</button>}>
          {d.low_stock.length === 0 && <Empty>Nothing is low.</Empty>}
          <ul className="text-sm">{d.low_stock.map((x, i) => <li key={i} className="flex justify-between py-0.5"><span>{x.name}</span><Badge tone={x.quantity === 0 ? "bad" : "warn"}>{x.quantity} left</Badge></li>)}</ul>
        </Card>
        <Card title="Expiring within 60 days">
          {d.expiring.length === 0 && <Empty>Nothing expiring soon.</Empty>}
          <ul className="text-sm">{d.expiring.map((b) => <li key={b.id} className="flex justify-between py-0.5"><span>{b.name} · {b.batch_no} · {b.quantity} pcs</span><Badge tone="warn">{b.expiry}</Badge></li>)}</ul>
        </Card>
      </div>
    </>
  );
}

// ---------- prescriptions + dispensing ----------
function Dispense({ rx, onDone }) {
  const [full, setFull] = useState(null);
  const [scan, setScan] = useState({});
  const [qty, setQty] = useState({});
  const [ack, setAck] = useState({});
  const [disc, setDisc] = useState(0);
  const [method, setMethod] = useState("cash");
  const [paid, setPaid] = useState(true);
  const [sub, setSub] = useState({});
  const [bill, setBill] = useState(null);
  const { busy, error, run } = useAsync();
  const load = () => api(`/pharm/rx/${rx.id}`).then(setFull).catch(() => {});
  useEffect(() => { load(); }, [rx.id]);
  if (!full) return <p className="text-sm text-slate-500">Loading...</p>;
  const lines = full.items.filter((i) => scan[i.idx]).map((i) => ({ idx: i.idx, barcode: scan[i.idx], qty: Number(qty[i.idx] || i.remaining), ack_allergy: !!ack[i.idx] }));
  const give = () => run(async () => { const r = await api(`/pharm/rx/${rx.id}/dispense`, { method: "POST", body: { lines, discount_pct: Number(disc) || 0, payment: { method, paid } } }); setBill(r.bill); setScan({}); setQty({}); setAck({}); await load(); onDone(); });
  const askSub = (idx) => run(async () => { const s = sub[idx]; await api(`/pharm/rx/${rx.id}/substitute`, { method: "POST", body: { idx, name: s.name, salt: s.salt || "", strength: s.strength || "", reason: s.reason || "Not in stock" } }); setSub({ ...sub, [idx]: null }); load(); });
  return (
    <div className="space-y-3 rounded-lg bg-slate-50 p-3 text-sm">
      <Alert tone="error">{error}</Alert>
      {full.allergy_warnings.length > 0 && <Alert tone="error">ALLERGY: {full.patient_name} is allergic to {full.allergies.join(", ")}. {full.allergy_warnings.join(" ")}</Alert>}
      {full.interaction_warnings.length > 0 && <Alert tone="warn">Interaction: {full.interaction_warnings.join(" · ")}</Alert>}
      {full.items.map((i) => {
        const s = full.substitutions.find((x) => x.idx === i.idx && x.status === "pending");
        return (
          <div key={i.idx} className="rounded-lg border border-slate-200 bg-white p-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span><b>{i.name}</b> {i.dose} · {i.times.length}x/day for {i.duration_days} days · need {i.qty_prescribed}, given {i.qty_dispensed}, left <b>{i.remaining}</b>{i.allergy && <Badge tone="bad"> ALLERGY</Badge>}</span>
              {i.remaining === 0 && <Badge tone="good">complete</Badge>}
            </div>
            {i.substitute && <p className="text-xs text-emerald-700">Doctor approved substitute: {i.substitute.name} {i.substitute.strength}</p>}
            {s && <p className="text-xs text-amber-700">Waiting for doctor to approve {s.name}...</p>}
            {i.remaining > 0 && (
              <div className="mt-1 flex flex-wrap items-center gap-2">
                <input className="input w-44 font-mono" placeholder="Scan barcode" value={scan[i.idx] || ""} onChange={(e) => setScan({ ...scan, [i.idx]: e.target.value })} />
                <input className="input w-20" type="number" min="1" max={i.remaining} placeholder={String(i.remaining)} value={qty[i.idx] || ""} onChange={(e) => setQty({ ...qty, [i.idx]: e.target.value })} />
                {(i.allergy || full.allergy_warnings.length > 0) && <label className="flex items-center gap-1 text-xs"><input type="checkbox" checked={!!ack[i.idx]} onChange={(e) => setAck({ ...ack, [i.idx]: e.target.checked })} />allergy checked</label>}
                {!s && !sub[i.idx] && <button className="btn-ghost py-1 text-xs" onClick={() => setSub({ ...sub, [i.idx]: { name: "" } })}>Not available: ask doctor for substitute</button>}
              </div>
            )}
            {sub[i.idx] && (
              <div className="mt-2 grid gap-2 sm:grid-cols-4">
                <input className="input" placeholder="Substitute name" value={sub[i.idx].name} onChange={(e) => setSub({ ...sub, [i.idx]: { ...sub[i.idx], name: e.target.value } })} />
                <input className="input" placeholder="Salt" value={sub[i.idx].salt || ""} onChange={(e) => setSub({ ...sub, [i.idx]: { ...sub[i.idx], salt: e.target.value } })} />
                <input className="input" placeholder="Strength e.g. 500mg" value={sub[i.idx].strength || ""} onChange={(e) => setSub({ ...sub, [i.idx]: { ...sub[i.idx], strength: e.target.value } })} />
                <button className="btn-primary py-1" disabled={busy || sub[i.idx].name.length < 2} onClick={() => askSub(i.idx)}>Send to doctor</button>
              </div>
            )}
          </div>
        );
      })}
      {full.status !== "dispensed" && (
        <div className="flex flex-wrap items-end gap-2">
          <Field label="Discount %"><input className="input w-20" type="number" min="0" max="100" value={disc} onChange={(e) => setDisc(e.target.value)} /></Field>
          <Field label="Payment"><select className="input" value={method} onChange={(e) => setMethod(e.target.value)}><option value="cash">Cash</option><option value="upi">UPI</option><option value="card">Card</option></select></Field>
          <label className="flex items-center gap-1 pb-2"><input type="checkbox" checked={paid} onChange={(e) => setPaid(e.target.checked)} />Paid now</label>
          <button className="btn-primary" disabled={busy || lines.length === 0} onClick={give}>Dispense and bill</button>
        </div>
      )}
      {bill && <Alert tone="ok">Bill {bill.bill_no}: {inr(bill.total)} (GST {inr(bill.gst_total)} included) · {bill.payment.status}</Alert>}
    </div>
  );
}

function Prescriptions() {
  const [rows, setRows] = useState([]);
  const [filter, setFilter] = useState("active");
  const [q, setQ] = useState("");
  const [code, setCode] = useState("");
  const [open, setOpen] = useState(null);
  const { error, run } = useAsync();
  const load = () => api(`/pharm/rx?status=${filter === "all" ? "" : filter}${q ? `&q=${encodeURIComponent(q)}` : ""}`).then(setRows).catch(() => {});
  useEffect(() => { load(); const t = setInterval(load, 30000); return () => clearInterval(t); }, [filter, q]);
  const openCode = (e) => { e.preventDefault(); run(async () => { const r = await api("/pharm/rx/open", { method: "POST", body: { code } }); setCode(""); setOpen(r.id); load(); }); };
  return (
    <Card title="Prescriptions">
      <Alert tone="error">{error}</Alert>
      <form onSubmit={openCode} className="mb-3 flex flex-wrap gap-2"><input className="input w-64" placeholder="Prescription code from patient's QR" value={code} onChange={(e) => setCode(e.target.value)} required /><button className="btn-primary">Open</button></form>
      <div className="mb-3 flex flex-wrap gap-2">
        <select className="input w-auto" value={filter} onChange={(e) => setFilter(e.target.value)}><option value="active">Active</option><option value="pending">Pending</option><option value="ready">Ready</option><option value="partial">Partly given</option><option value="dispensed">Given</option><option value="all">All</option></select>
        <input className="input w-56" placeholder="Search name, health ID, code" value={q} onChange={(e) => setQ(e.target.value)} />
      </div>
      {rows.length === 0 && <Empty>No prescriptions. Ask the patient to show the QR code, or wait for an online order.</Empty>}
      <ul className="divide-y divide-slate-100 text-sm">
        {rows.map((r) => (
          <li key={r.id} className="space-y-2 py-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <span><b>{r.patient_name}</b> · {r.patient_health_id || "no ID"} · {r.patient_age ?? "?"} yrs · Dr. {r.doctor_name} · {r.code}
                <span className="block text-slate-500">{r.items.map((i) => `${i.name} ${i.dose} ×${i.qty_prescribed}`).join(", ")}</span></span>
              <span className="flex items-center gap-2">{r.allergy_warnings.length > 0 && <Badge tone="bad">ALLERGY</Badge>}<Badge tone={ST[r.status][0]}>{ST[r.status][1]}</Badge></span>
            </div>
            <div className="flex gap-2">
              <button className="btn-ghost py-1" onClick={() => setOpen(open === r.id ? null : r.id)}>{open === r.id ? "Close" : r.status === "dispensed" ? "View" : "Dispense"}</button>
              {r.status === "pending" && <button className="btn-ghost py-1" onClick={() => run(async () => { await api(`/pharm/rx/${r.id}/ready`, { method: "POST" }); load(); })}>Mark ready</button>}
            </div>
            {open === r.id && <Dispense rx={r} onDone={load} />}
          </li>
        ))}
      </ul>
    </Card>
  );
}

// ---------- stock ----------
const blankBatch = { name: "", salt: "", strength: "", batch_no: "", quantity: "", expiry: "", mrp: "", gst: 12, schedule: "none", barcode: "", min_qty: 10 };
function Stock() {
  const [d, setD] = useState(null);
  const [n, setN] = useState(blankBatch);
  const [delta, setDelta] = useState({});
  const [sup, setSup] = useState([]);
  const [pos, setPos] = useState([]);
  const [ns, setNs] = useState({ name: "", phone: "", gstin: "" });
  const [po, setPo] = useState({ supplier_id: "", name: "", qty: "", rate: "" });
  const [recv, setRecv] = useState(null);
  const { error, run } = useAsync();
  const load = () => { api("/pharm/stock").then(setD).catch(() => {}); api("/pharm/suppliers").then(setSup).catch(() => {}); api("/pharm/purchase-orders").then(setPos).catch(() => {}); };
  useEffect(() => { load(); }, []);
  const add = (e) => { e.preventDefault(); run(async () => { await api("/pharm/stock", { method: "POST", body: { ...n, quantity: +n.quantity, mrp: +n.mrp, gst: +n.gst, min_qty: +n.min_qty } }); setN(blankBatch); load(); }); };
  const adj = (id, sign, reason) => run(async () => { await api(`/pharm/stock/${id}`, { method: "PATCH", body: { delta: sign * Number(delta[id] || 0), reason } }); setDelta({ ...delta, [id]: "" }); load(); });
  const startRecv = (p) => setRecv({ id: p.id, lines: p.lines.map((l) => ({ name: l.name, salt: "", strength: "", batch_no: "", quantity: l.qty, expiry: "", mrp: "", gst: 12, schedule: "none", barcode: "" })) });
  const setR = (i, k, v) => setRecv({ ...recv, lines: recv.lines.map((l, j) => (j === i ? { ...l, [k]: v } : l)) });
  return (
    <>
      <Alert tone="error">{error}</Alert>
      {d && (d.expired.length > 0 || d.expiring.length > 0 || d.low.length > 0) && <Alert tone="warn">{d.expired.length} expired · {d.expiring.length} expiring within 60 days · {d.low.length} low. Expired batches are blocked from billing.</Alert>}
      <Card title="Add medicine batch">
        <form className="grid gap-3 md:grid-cols-4" onSubmit={add}>
          <Field label="Medicine name"><input className="input" required value={n.name} onChange={(e) => setN({ ...n, name: e.target.value })} /></Field>
          <Field label="Salt / generic"><input className="input" value={n.salt} onChange={(e) => setN({ ...n, salt: e.target.value })} /></Field>
          <Field label="Strength (500mg)"><input className="input" value={n.strength} onChange={(e) => setN({ ...n, strength: e.target.value })} /></Field>
          <Field label="Batch no."><input className="input" required value={n.batch_no} onChange={(e) => setN({ ...n, batch_no: e.target.value })} /></Field>
          <Field label="Quantity"><input className="input" type="number" min="0" required value={n.quantity} onChange={(e) => setN({ ...n, quantity: e.target.value })} /></Field>
          <Field label="Expiry date"><input className="input" type="date" required value={n.expiry} onChange={(e) => setN({ ...n, expiry: e.target.value })} /></Field>
          <Field label="MRP per unit (₹, incl. GST)"><input className="input" type="number" min="0" step="any" required value={n.mrp} onChange={(e) => setN({ ...n, mrp: e.target.value })} /></Field>
          <Field label="GST %"><select className="input" value={n.gst} onChange={(e) => setN({ ...n, gst: e.target.value })}>{[0, 5, 12, 18].map((g) => <option key={g}>{g}</option>)}</select></Field>
          <Field label="Schedule (law)"><select className="input" value={n.schedule} onChange={(e) => setN({ ...n, schedule: e.target.value })}>{SCHED.map((s) => <option key={s} value={s}>{s === "none" ? "Not scheduled" : `Schedule ${s}`}</option>)}</select></Field>
          <Field label="Barcode (blank = we print one)"><input className="input font-mono" value={n.barcode} onChange={(e) => setN({ ...n, barcode: e.target.value })} /></Field>
          <Field label="Alert at or below"><input className="input" type="number" min="0" value={n.min_qty} onChange={(e) => setN({ ...n, min_qty: e.target.value })} /></Field>
          <div className="flex items-end"><button className="btn-primary">Add batch</button></div>
        </form>
        <p className="mt-2 text-xs text-slate-500">Set the Schedule correctly. Only batches marked H, H1 or X go into the legal register and are refused without a prescription.</p>
      </Card>
      <Card title="Stock">
        {d?.batches.length === 0 && <Empty>No stock yet.</Empty>}
        <ul className="divide-y divide-slate-100 text-sm">
          {d?.batches.map((b) => (
            <li key={b.id} className={`flex flex-wrap items-center justify-between gap-2 py-2 ${b.expired ? "bg-red-50" : ""}`}>
              <span><b>{b.name}</b> {b.salt && <span className="text-slate-500">({b.salt})</span>} · batch {b.batch_no} · <b>{b.quantity}</b> pcs · exp {b.expiry} · {inr(b.mrp)} · GST {b.gst}% {b.schedule !== "none" && <Badge tone="info">Sch {b.schedule}</Badge>} {b.expired && <Badge tone="bad">EXPIRED: blocked</Badge>} {b.expiring && <Badge tone="warn">expires soon</Badge>}
                <span className="block font-mono text-xs text-slate-500">barcode {b.barcode}</span></span>
              <span className="flex items-center gap-1">
                <input className="input w-20" type="number" min="0" placeholder="qty" value={delta[b.id] ?? ""} onChange={(e) => setDelta({ ...delta, [b.id]: e.target.value })} />
                <button className="btn-ghost py-1" disabled={!delta[b.id]} onClick={() => adj(b.id, 1, "received")}>+ Add</button>
                <button className="btn-ghost py-1" disabled={!delta[b.id]} onClick={() => adj(b.id, -1, b.expired ? "expired write-off" : "adjustment")}>- Remove</button>
                {b.quantity === 0 && <button className="btn-ghost py-1" onClick={() => run(async () => { await api(`/pharm/stock/${b.id}`, { method: "DELETE" }); load(); })}>Delete</button>}
              </span>
            </li>
          ))}
        </ul>
      </Card>
      <Card title="Suppliers">
        <form className="mb-3 grid gap-2 sm:grid-cols-4" onSubmit={(e) => { e.preventDefault(); run(async () => { await api("/pharm/suppliers", { method: "POST", body: ns }); setNs({ name: "", phone: "", gstin: "" }); load(); }); }}>
          <input className="input" placeholder="Supplier name" required value={ns.name} onChange={(e) => setNs({ ...ns, name: e.target.value })} />
          <input className="input" placeholder="Phone" value={ns.phone} onChange={(e) => setNs({ ...ns, phone: e.target.value })} />
          <input className="input" placeholder="GSTIN" value={ns.gstin} onChange={(e) => setNs({ ...ns, gstin: e.target.value })} />
          <button className="btn-primary">Add supplier</button>
        </form>
        <ul className="text-sm">{sup.map((s) => <li key={s.id} className="py-0.5"><b>{s.name}</b> · {s.phone} · {s.gstin}</li>)}</ul>
      </Card>
      <Card title="Purchase orders">
        <form className="mb-3 grid gap-2 sm:grid-cols-5" onSubmit={(e) => { e.preventDefault(); run(async () => { await api("/pharm/purchase-orders", { method: "POST", body: { supplier_id: po.supplier_id, lines: [{ name: po.name, qty: +po.qty, rate: +po.rate || 0 }] } }); setPo({ supplier_id: po.supplier_id, name: "", qty: "", rate: "" }); load(); }); }}>
          <select className="input" required value={po.supplier_id} onChange={(e) => setPo({ ...po, supplier_id: e.target.value })}><option value="">Supplier...</option>{sup.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select>
          <input className="input" placeholder="Medicine" required value={po.name} onChange={(e) => setPo({ ...po, name: e.target.value })} />
          <input className="input" type="number" min="1" placeholder="Qty" required value={po.qty} onChange={(e) => setPo({ ...po, qty: e.target.value })} />
          <input className="input" type="number" min="0" step="any" placeholder="Rate ₹" value={po.rate} onChange={(e) => setPo({ ...po, rate: e.target.value })} />
          <button className="btn-primary">Create PO</button>
        </form>
        <ul className="divide-y divide-slate-100 text-sm">
          {pos.map((p) => (
            <li key={p.id} className="space-y-2 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2"><span><b>{p.po_no}</b> · {p.supplier_name} · {p.lines.map((l) => `${l.name}×${l.qty}`).join(", ")} · {inr(p.total)}</span>
                <span className="flex items-center gap-2"><Badge tone={p.status === "received" ? "good" : p.status === "cancelled" ? "muted" : "info"}>{p.status}</Badge>
                  {p.status === "ordered" && <><button className="btn-primary py-1" onClick={() => startRecv(p)}>Receive goods</button><button className="btn-ghost py-1" onClick={() => run(async () => { await api(`/pharm/purchase-orders/${p.id}/cancel`, { method: "POST" }); load(); })}>Cancel</button></>}</span></div>
              {recv?.id === p.id && (
                <div className="space-y-2 rounded-lg bg-slate-50 p-2">
                  {recv.lines.map((l, i) => (
                    <div key={i} className="grid gap-2 sm:grid-cols-6">
                      <input className="input" value={l.name} onChange={(e) => setR(i, "name", e.target.value)} />
                      <input className="input" placeholder="Salt" value={l.salt} onChange={(e) => setR(i, "salt", e.target.value)} />
                      <input className="input" placeholder="Batch no." value={l.batch_no} onChange={(e) => setR(i, "batch_no", e.target.value)} />
                      <input className="input" type="date" value={l.expiry} onChange={(e) => setR(i, "expiry", e.target.value)} />
                      <input className="input" type="number" placeholder="MRP" value={l.mrp} onChange={(e) => setR(i, "mrp", e.target.value)} />
                      <select className="input" value={l.schedule} onChange={(e) => setR(i, "schedule", e.target.value)}>{SCHED.map((s) => <option key={s} value={s}>{s === "none" ? "No schedule" : `Sch ${s}`}</option>)}</select>
                    </div>
                  ))}
                  <button className="btn-primary py-1" onClick={() => run(async () => { await api(`/pharm/purchase-orders/${p.id}/receive`, { method: "POST", body: { lines: recv.lines.map((l) => ({ ...l, quantity: +l.quantity, mrp: +l.mrp, gst: +l.gst })) } }); setRecv(null); load(); })}>Add to stock</button>
                </div>
              )}
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}

// ---------- billing ----------
function Billing() {
  const [rows, setRows] = useState([]);
  const [f, setF] = useState("");
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(null);
  const [ret, setRet] = useState({});
  const [sale, setSale] = useState({ barcode: "", qty: 1, patient: "" });
  const [cart, setCart] = useState([]);
  const [method, setMethod] = useState("cash");
  const { error, run } = useAsync();
  const load = () => api(`/pharm/bills?${f ? `status=${f}&` : ""}${q ? `q=${encodeURIComponent(q)}` : ""}`).then(setRows).catch(() => {});
  useEffect(() => { load(); }, [f, q]);
  const doReturn = (b) => run(async () => {
    const lines = Object.entries(ret).filter(([k, v]) => k.startsWith(b.id) && v?.qty).map(([k, v]) => ({ line_idx: Number(k.split(":")[1]), qty: Number(v.qty), reason: v.reason || "unused" }));
    if (!lines.length) return;
    await api(`/pharm/bills/${b.id}/return`, { method: "POST", body: { lines } }); setRet({}); load();
  });
  return (
    <>
      <Alert tone="error">{error}</Alert>
      <Card title="Counter sale (no prescription)">
        <div className="flex flex-wrap items-end gap-2">
          <Field label="Scan barcode"><input className="input w-44 font-mono" value={sale.barcode} onChange={(e) => setSale({ ...sale, barcode: e.target.value })} /></Field>
          <Field label="Qty"><input className="input w-20" type="number" min="1" value={sale.qty} onChange={(e) => setSale({ ...sale, qty: e.target.value })} /></Field>
          <button className="btn-ghost" disabled={!sale.barcode} onClick={() => { setCart([...cart, { barcode: sale.barcode, qty: +sale.qty || 1 }]); setSale({ ...sale, barcode: "", qty: 1 }); }}>Add</button>
          <Field label="Patient (optional)"><input className="input" value={sale.patient} onChange={(e) => setSale({ ...sale, patient: e.target.value })} /></Field>
          <Field label="Payment"><select className="input" value={method} onChange={(e) => setMethod(e.target.value)}><option value="cash">Cash</option><option value="upi">UPI</option><option value="card">Card</option></select></Field>
          <button className="btn-primary" disabled={!cart.length} onClick={() => run(async () => { await api("/pharm/sales", { method: "POST", body: { lines: cart, patient_name: sale.patient, payment: { method, paid: true } } }); setCart([]); load(); })}>Bill {cart.length} item(s)</button>
        </div>
        {cart.length > 0 && <p className="mt-2 font-mono text-xs">{cart.map((c) => `${c.barcode}×${c.qty}`).join("  ")}</p>}
        <p className="mt-2 text-xs text-slate-500">Schedule H, H1 and X medicines are refused here. Expired batches are blocked.</p>
      </Card>
      <Card title="Bills" action={<span className="flex gap-2"><input className="input w-40" placeholder="Bill no. / name" value={q} onChange={(e) => setQ(e.target.value)} /><select className="input w-auto" value={f} onChange={(e) => setF(e.target.value)}><option value="">All</option><option value="pending">Pending</option><option value="paid">Paid</option></select></span>}>
        {rows.length === 0 && <Empty>No bills.</Empty>}
        <ul className="divide-y divide-slate-100 text-sm">
          {rows.map((b) => (
            <li key={b.id} className="space-y-2 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span><b>{b.bill_no}</b> · {b.patient_name} · {b.date}<span className="block text-slate-500">GST {inr(b.gst_total)} (CGST {inr(b.cgst)} + SGST {inr(b.sgst)}) · discount {inr(b.discount)}{b.refunded > 0 && ` · refunded ${inr(b.refunded)}`}</span></span>
                <span className="flex items-center gap-2"><b>{inr(b.total)}</b>
                  {b.payment.status === "paid" ? <Badge tone="good">paid {b.payment.method}</Badge> : <><Badge tone="warn">pending</Badge><button className="btn-primary py-1" onClick={() => run(async () => { await api(`/pharm/bills/${b.id}/payment`, { method: "POST", body: { method: "cash", paid: true } }); load(); })}>Mark paid</button></>}
                  <button className="btn-ghost py-1" onClick={() => setOpen(open === b.id ? null : b.id)}>Return</button></span>
              </div>
              {open === b.id && (
                <div className="space-y-2 rounded-lg bg-slate-50 p-2">
                  {b.lines.map((l, i) => (
                    <div key={i} className="flex flex-wrap items-center gap-2">
                      <span className="min-w-48 flex-1">{l.name} · batch {l.batch_no} · sold {l.qty}, returned {l.returned || 0}</span>
                      <input className="input w-20" type="number" min="1" max={l.qty - (l.returned || 0)} placeholder="qty" value={ret[`${b.id}:${i}`]?.qty || ""} onChange={(e) => setRet({ ...ret, [`${b.id}:${i}`]: { ...ret[`${b.id}:${i}`], qty: e.target.value } })} />
                      <select className="input w-auto" value={ret[`${b.id}:${i}`]?.reason || "unused"} onChange={(e) => setRet({ ...ret, [`${b.id}:${i}`]: { ...ret[`${b.id}:${i}`], reason: e.target.value } })}>
                        <option value="unused">Unused (back on shelf)</option><option value="wrong_item">We gave the wrong item</option><option value="damaged">Damaged</option><option value="expired">Expired</option><option value="other">Other</option></select>
                    </div>
                  ))}
                  <button className="btn-primary py-1" onClick={() => doReturn(b)}>Refund</button>
                </div>
              )}
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}

// ---------- reports ----------
function Reports() {
  const [period, setPeriod] = useState("day");
  const [date, setDate] = useState(isoToday());
  const [r, setR] = useState(null);
  const [sch, setSch] = useState("H1");
  const [reg, setReg] = useState([]);
  const { error, run } = useAsync();
  useEffect(() => { api(`/pharm/reports/sales?period=${period}&date=${date}`).then(setR).catch(() => {}); }, [period, date]);
  useEffect(() => { api(`/pharm/reports/schedule?schedule=${sch}`).then(setReg).catch(() => {}); }, [sch]);
  return (
    <>
      <Alert tone="error">{error}</Alert>
      <Card title="Sales" action={<span className="flex gap-2"><select className="input w-auto" value={period} onChange={(e) => setPeriod(e.target.value)}><option value="day">Day</option><option value="month">Month</option></select><input className="input w-auto" type="date" value={date} onChange={(e) => setDate(e.target.value)} /></span>}>
        {r && (
          <>
            <div className="grid grid-cols-2 gap-4 md:grid-cols-4"><Stat label="Net sales" value={inr(r.net)} sub={`${r.bills} bills`} /><Stat label="GST included" value={inr(r.gst)} /><Stat label="Refunds" value={inr(r.refunds)} /><Stat label="Unpaid" value={inr(r.pending_amount)} /></div>
            <p className="mt-2 text-sm text-slate-600">Collected: {Object.entries(r.by_method).map(([k, v]) => `${k} ${inr(v)}`).join(" · ") || "nothing yet"}</p>
            {period === "month" && <div className="mt-2 overflow-x-auto"><table className="w-full text-left text-sm"><thead className="text-xs text-slate-500"><tr><th>Date</th><th>Bills</th><th>Sales</th></tr></thead><tbody>{r.by_day.map((d) => <tr key={d.date}><td>{d.date}</td><td>{d.bills}</td><td>{inr(d.sales)}</td></tr>)}</tbody></table></div>}
            <p className="mt-3 text-xs font-semibold text-slate-500">Top medicines</p>
            <ul className="text-sm">{r.top_items.map((i) => <li key={i.name} className="flex justify-between"><span>{i.name}</span><span>{i.qty} pcs · {inr(i.amount)}</span></li>)}</ul>
          </>
        )}
      </Card>
      <Card title="Schedule H / H1 / X register" action={<span className="flex gap-2"><select className="input w-auto" value={sch} onChange={(e) => setSch(e.target.value)}>{["H", "H1", "X"].map((s) => <option key={s} value={s}>Schedule {s}</option>)}</select><button className="btn-ghost py-1" onClick={() => run(() => download(`/pharm/reports/schedule.csv?schedule=${sch}`, `schedule-${sch}-register.csv`))}>Download CSV</button></span>}>
        {reg.length === 0 && <Empty>No Schedule {sch} sales recorded.</Empty>}
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            {reg.length > 0 && <thead className="text-xs text-slate-500"><tr><th className="pr-3">Date</th><th className="pr-3">Medicine</th><th className="pr-3">Batch</th><th className="pr-3">Qty</th><th className="pr-3">Patient</th><th className="pr-3">Doctor (reg. no.)</th><th>Rx</th></tr></thead>}
            <tbody>{reg.map((x) => <tr key={x.id}><td className="pr-3">{x.date}</td><td className="pr-3">{x.drug}</td><td className="pr-3">{x.batch_no}</td><td className="pr-3">{x.qty}{x.returned > 0 && ` (−${x.returned})`}</td><td className="pr-3">{x.patient_name}, {x.patient_age ?? "?"}y</td><td className="pr-3">{x.doctor_name} ({x.doctor_license || "n/a"})</td><td>{x.rx_code}</td></tr>)}</tbody>
          </table>
        </div>
        <p className="mt-2 text-xs text-slate-500">Keep this register for the period your drug inspector requires. It only lists batches you marked as Schedule H, H1 or X in Stock.</p>
      </Card>
    </>
  );
}

const TABS = [["dashboard", "Dashboard"], ["rx", "Prescriptions"], ["stock", "Stock & purchase"], ["billing", "Billing"], ["reports", "Reports"], ["online", "Online orders & profile"]];

export default function PharmDesk() {
  const { user } = useAuth();
  const [tab, setTab] = useState(() => { try { return sessionStorage.getItem("ph_tab") || "dashboard"; } catch { return "dashboard"; } });
  const go = (t) => { setTab(t); try { sessionStorage.setItem("ph_tab", t); } catch { /* ignore */ } };
  return (
    <>
      <h1 className="text-xl font-bold">Pharmacy</h1>
      {user.approved === false && <Alert tone="warn">Your account is awaiting admin verification. You can look around, but dispensing and stock changes are locked.</Alert>}
      <div className="flex flex-wrap gap-2" role="tablist">{TABS.map(([k, l]) => <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "btn-primary py-1" : "btn-ghost py-1"} onClick={() => go(k)}>{l}</button>)}</div>
      {tab === "dashboard" && <Dashboard go={go} />}
      {tab === "rx" && <Prescriptions />}
      {tab === "stock" && <Stock />}
      {tab === "billing" && <Billing />}
      {tab === "reports" && <Reports />}
      {tab === "online" && <PharmacistHome />}
    </>
  );
}