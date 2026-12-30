// OPD live queue: patients see their token position + wait time; hospital desk runs the queue.
import { useEffect, useState } from "react";
import { api } from "../api.js";
import { useAuth } from "../auth.jsx";
import { Alert, Badge, Card, Empty, Field, Stat, useAsync } from "../components/ui.jsx";

const DEPTS = ["OPD", "Emergency", "Pharmacy", "Lab", "Radiology"];

function PatientQueue() {
  const [toks, setToks] = useState([]);
  const [hospitals, setHospitals] = useState([]);
  const [hid, setHid] = useState("");
  const [dept, setDept] = useState("OPD");
  const [msg, setMsg] = useState("");
  const { busy, error, run } = useAsync();
  const load = () => api("/opd/my").then(setToks).catch(() => {});
  useEffect(() => {
    load();
    api("/hospitals").then((h) => { setHospitals(h); if (h[0]) setHid(h[0].id); }).catch(() => {});
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, []);
  const take = () => run(async () => { await api(`/hospitals/${hid}/tokens`, { method: "POST", body: { department: dept } }); setMsg("Token taken. This page updates every 10 seconds."); load(); });
  const cancel = (id) => run(async () => { await api(`/opd/tokens/${id}/cancel`, { method: "POST" }); load(); });
  return (
    <>
      <Alert tone="error">{error}</Alert><Alert tone="ok">{msg}</Alert>
      <Card title="Take a token">
        <div className="grid gap-3 md:grid-cols-4">
          <div className="md:col-span-2"><Field label="Hospital"><select className="input" value={hid} onChange={(e) => setHid(e.target.value)}>{hospitals.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}</select></Field></div>
          <Field label="Department"><select className="input" value={dept} onChange={(e) => setDept(e.target.value)}>{DEPTS.map((d) => <option key={d}>{d}</option>)}</select></Field>
          <div className="flex items-end"><button className="btn" onClick={take} disabled={busy || !hid}>Get token</button></div>
        </div>
      </Card>
      <Card title="My tokens today">
        {toks.length === 0 && <Empty>No tokens today.</Empty>}
        <div className="grid gap-3 md:grid-cols-2">
          {toks.map((t) => (
            <div key={t.id} className="rounded-xl border border-slate-200 p-3">
              <div className="flex items-center justify-between"><b>{t.hospital}</b><Badge tone={t.status === "serving" ? "good" : t.status === "waiting" ? "warn" : "muted"}>{t.status}</Badge></div>
              <p className="text-sm text-slate-500">{t.department}</p>
              <div className="mt-2 grid grid-cols-3 gap-2">
                <Stat label="Your token" value={`#${t.number}`} />
                <Stat label="Now serving" value={t.now_serving ? `#${t.now_serving}` : "-"} />
                {t.status === "waiting" && <Stat label="Wait" value={`~${t.est_wait_min} min`} sub={`${t.people_ahead} ahead`} />}
              </div>
              {t.status === "serving" && <p className="mt-2 text-sm font-semibold text-emerald-700">It is your turn. Please go to the counter.</p>}
              {t.status === "waiting" && <button className="btn-ghost mt-2" onClick={() => cancel(t.id)}>Cancel token</button>}
            </div>
          ))}
        </div>
      </Card>
    </>
  );
}

function Row({ t, children }) {
  return <li className="flex items-center justify-between py-1.5 text-sm"><span><b>#{t.number}</b> {t.name}</span><span className="flex gap-1">{children}</span></li>;
}

function DeskQueue({ hospitalId }) {
  const [dept, setDept] = useState("OPD");
  const [c, setC] = useState(null);
  const { busy, error, run } = useAsync();
  const load = () => api(`/opd/me/console?department=${dept}`).then(setC).catch(() => {});
  useEffect(() => { load(); const t = setInterval(load, 8000); return () => clearInterval(t); }, [dept]);
  const act = (fn) => run(async () => { await fn(); load(); });
  const next = () => act(() => api(`/hospitals/me/queue/next?department=${dept}`, { method: "POST" }));
  const one = (id, what) => act(() => api(`/opd/me/${id}/${what}`, { method: "POST" }));
  const boardUrl = hospitalId ? `${location.origin}/opd-board/${hospitalId}` : "";
  return (
    <>
      <Alert tone="error">{error}</Alert>
      <Card title="Queue desk" action={<select className="input w-auto" value={dept} onChange={(e) => setDept(e.target.value)}>{DEPTS.map((d) => <option key={d}>{d}</option>)}</select>}>
        {!c ? <Empty>Loading...</Empty> : (
          <>
            <div className="grid grid-cols-3 gap-2"><Stat label="Waiting" value={c.waiting.length} /><Stat label="Done today" value={c.done} /><Stat label="Avg consult" value={`${c.avg_min} min`} /></div>
            <div className="my-3 flex flex-wrap items-center gap-2">
              <button className="btn" onClick={next} disabled={busy}>Call next patient</button>
              {boardUrl && <a className="text-sm text-brand-700 underline" href={boardUrl} target="_blank" rel="noreferrer">Open waiting-room TV board</a>}
            </div>
            <h3 className="text-sm font-semibold">Now serving</h3>
            {c.serving.length === 0 && <Empty>Nobody.</Empty>}
            <ul className="divide-y divide-slate-100">{c.serving.map((t) => <Row key={t.id} t={t}><button className="btn-ghost" onClick={() => one(t.id, "done")}>Done</button><button className="btn-ghost" onClick={() => one(t.id, "skip")}>No-show</button></Row>)}</ul>
            <h3 className="mt-3 text-sm font-semibold">Waiting</h3>
            {c.waiting.length === 0 && <Empty>Queue is empty.</Empty>}
            <ul className="divide-y divide-slate-100">{c.waiting.map((t) => <Row key={t.id} t={t} />)}</ul>
            {c.skipped.length > 0 && (<><h3 className="mt-3 text-sm font-semibold">Skipped</h3><ul className="divide-y divide-slate-100">{c.skipped.map((t) => <Row key={t.id} t={t}><button className="btn-ghost" onClick={() => one(t.id, "recall")}>Recall</button></Row>)}</ul></>)}
          </>
        )}
      </Card>
    </>
  );
}

export default function Queue() {
  const { user } = useAuth();
  const [hid, setHid] = useState("");
  useEffect(() => { if (user.role === "hospital") api("/hospitals/me").then((h) => setHid(h?.id || "")).catch(() => {}); }, []);
  return (
    <>
      <h1 className="text-xl font-bold">OPD queue &amp; live token</h1>
      {user.role === "patient" ? <PatientQueue /> : <DeskQueue hospitalId={hid} />}
    </>
  );
}