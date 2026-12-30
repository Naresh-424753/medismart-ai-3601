// Public waiting-room TV board (no login, no patient names).
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api } from "../api.js";

export default function OpdBoard() {
  const { hid } = useParams();
  const [d, setD] = useState(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    const load = () => api(`/public/opd-board/${hid}`).then((x) => { setD(x); setErr(""); }).catch((e) => setErr(e.message));
    load();
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [hid]);
  return (
    <main className="min-h-screen bg-slate-900 p-6 text-white">
      <h1 className="text-center text-3xl font-bold">{d?.hospital || "Queue board"}</h1>
      {err && <p className="mt-4 text-center text-red-300">{err}</p>}
      <div className="mx-auto mt-8 grid max-w-5xl gap-6 md:grid-cols-2">
        {d?.departments?.length === 0 && <p className="col-span-2 text-center text-slate-300">No tokens today yet.</p>}
        {d?.departments?.map((x) => (
          <section key={x.department} className="rounded-2xl bg-slate-800 p-6 text-center">
            <h2 className="text-xl font-semibold text-slate-200">{x.department}</h2>
            <p className="mt-2 text-sm text-slate-400">Now serving</p>
            <p className="text-7xl font-extrabold text-emerald-400">{x.now_serving ? `#${x.now_serving}` : "-"}</p>
            <p className="mt-3 text-sm text-slate-300">Next: {x.next.length ? x.next.map((n) => `#${n}`).join("  ") : "-"} · {x.waiting} waiting</p>
          </section>
        ))}
      </div>
    </main>
  );
}