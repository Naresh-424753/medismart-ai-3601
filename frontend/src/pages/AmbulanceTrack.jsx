// Live ambulance map for patient / family / hospital; driver mode posts GPS while a request is active.
import { useEffect, useRef, useState } from "react";
import { api } from "../api.js";

export function TrackPanel({ aid }) {
  const [t, setT] = useState(null);
  useEffect(() => {
    const load = () => api(`/emergency/alerts/${aid}/track`).then(setT).catch(() => {});
    load();
    const i = setInterval(load, 5000);
    return () => clearInterval(i);
  }, [aid]);
  if (!t) return <p className="text-xs text-slate-500">Loading live position...</p>;
  const pt = t.location || (t.pickup.lat != null ? t.pickup : null);
  const d = 0.01;
  const map = pt ? `https://www.openstreetmap.org/export/embed.html?bbox=${pt.lon - d}%2C${pt.lat - d}%2C${pt.lon + d}%2C${pt.lat + d}&layer=mapnik&marker=${pt.lat}%2C${pt.lon}` : null;
  return (
    <div className="mt-2 space-y-1 rounded-lg bg-slate-50 p-2 text-sm">
      {t.location ? (
        <p>{t.stale ? <b className="text-amber-700">Signal weak (last seen {t.age_s}s ago). </b> : <b className="text-emerald-700">Live. </b>}
          {t.location.distance_km != null && `${t.location.distance_km} km away`}{t.location.eta_min != null && ` · ETA ~${t.location.eta_min} min`}</p>
      ) : <p className="text-slate-500">Ambulance location not shared yet.</p>}
      {map && <iframe title="Live map" src={map} className="h-56 w-full rounded border border-slate-200" loading="lazy" />}
      {t.location && <a className="text-xs text-brand-700 underline" target="_blank" rel="noreferrer" href={`https://www.openstreetmap.org/?mlat=${t.location.lat}&mlon=${t.location.lon}#map=16/${t.location.lat}/${t.location.lon}`}>Open bigger map</a>}
    </div>
  );
}

// Driver side: shares GPS every ~8 s while switched on.
export function ShareLocation({ aid }) {
  const [on, setOn] = useState(false);
  const [note, setNote] = useState("");
  const last = useRef(0);
  useEffect(() => {
    if (!on || !navigator.geolocation) return undefined;
    const id = navigator.geolocation.watchPosition(
      (p) => {
        if (Date.now() - last.current < 8000) return;
        last.current = Date.now();
        api(`/emergency/alerts/${aid}/location`, { method: "POST", body: { lat: p.coords.latitude, lon: p.coords.longitude } })
          .then((r) => setNote(`Sent. ETA ${r.eta_min ?? "-"} min`)).catch((e) => setNote(e.message));
      },
      () => setNote("Location permission denied"), { enableHighAccuracy: true, maximumAge: 5000 });
    return () => navigator.geolocation.clearWatch(id);
  }, [on, aid]);
  return (
    <div className="mt-1 flex items-center gap-2 text-sm">
      <button className={on ? "btn-danger" : "btn"} onClick={() => setOn(!on)}>{on ? "Stop sharing" : "Share live location"}</button><span className="text-xs text-slate-500">{note}</span>
    </div>
  );
}