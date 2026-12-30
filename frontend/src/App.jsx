import { lazy, Suspense, useEffect, useState } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "./auth.jsx";
import Layout from "./components/Layout.jsx";
import { ForgotPassword, Login, Register } from "./pages/Auth.jsx";
const Home = lazy(() => import("./pages/Home.jsx"));
const Risk = lazy(() => import("./pages/Risk.jsx"));
const PatientReport = lazy(() => import("./pages/PatientReport.jsx"));
const Reports = lazy(() => import("./pages/Reports.jsx"));
const Chat = lazy(() => import("./pages/Chat.jsx"));
const AiDoctors = lazy(() => import("./pages/AiDoctors.jsx"));
const Medicines = lazy(() => import("./pages/Medicines.jsx"));
const Appointments = lazy(() => import("./pages/Appointments.jsx"));
const Vitals = lazy(() => import("./pages/Vitals.jsx"));
const Emergency = lazy(() => import("./pages/Emergency.jsx"));
const Profile = lazy(() => import("./pages/Profile.jsx"));
const PublicCard = lazy(() => import("./pages/PublicCard.jsx"));
const Analytics = lazy(() => import("./pages/Analytics.jsx"));
const Wellness = lazy(() => import("./pages/Wellness.jsx"));
const Labs = lazy(() => import("./pages/Labs.jsx"));
const Hospitals = lazy(() => import("./pages/Hospitals.jsx"));
const Blood = lazy(() => import("./pages/Blood.jsx"));
const Prescribe = lazy(() => import("./pages/Prescribe.jsx"));
const ImageAI = lazy(() => import("./pages/ImageAI.jsx"));
const Messages = lazy(() => import("./pages/Messages.jsx"));
const Extras = lazy(() => import("./pages/Extras.jsx"));
const HospitalOps = lazy(() => import("./pages/HospitalOps.jsx"));
const Kiosk = lazy(() => import("./pages/Kiosk.jsx"));
const EarlyWarning = lazy(() => import("./pages/EarlyWarning.jsx"));
const Federated = lazy(() => import("./pages/Federated.jsx"));
const SecondOpinion = lazy(() => import("./pages/SecondOpinion.jsx"));
const Call = lazy(() => import("./pages/Call.jsx"));
const Wearables = lazy(() => import("./pages/Wearables.jsx"));
const RxScan = lazy(() => import("./pages/RxScan.jsx"));
const RxVerify = lazy(() => import("./pages/RxVerify.jsx"));
const RecordSecurity = lazy(() => import("./pages/RecordSecurity.jsx"));
import Contact, { ContactFab } from "./pages/Contact.jsx";
const Site = lazy(() => import("./pages/Site.jsx"));
const Install = lazy(() => import("./pages/Install.jsx"));
const Passport = lazy(() => import("./pages/Passport.jsx"));
const PassportView = lazy(() => import("./pages/PassportView.jsx"));
const PassportScan = lazy(() => import("./pages/PassportScan.jsx"));
const Bills = lazy(() => import("./pages/Bills.jsx"));
const Queue = lazy(() => import("./pages/Queue.jsx"));
const OpdBoard = lazy(() => import("./pages/OpdBoard.jsx"));
const CarePlan = lazy(() => import("./pages/CarePlan.jsx"));
const Claims = lazy(() => import("./pages/Claims.jsx"));
const SiteAdmin = lazy(() => import("./pages/SiteAdmin.jsx"));

function Loading({ slowHint }) {
  const [slow, setSlow] = useState(false);
  useEffect(() => { const t = setTimeout(() => setSlow(true), 4000); return () => clearTimeout(t); }, []);
  return (
    <div className="p-8 text-center text-slate-500">
      <div className="mx-auto mb-3 h-8 w-8 animate-spin rounded-full border-4 border-slate-200 border-t-blue-600" />
      Loading…
      {slow && slowHint && <p className="mt-2 text-xs">The server was asleep and is waking up. The first load can take up to a minute, then it is fast.</p>}
    </div>
  );
}

function Protected({ children }) {
  const { user, loading } = useAuth();
  const loc = useLocation();
  if (loading) return <Loading slowHint />;
  return user ? children : <Navigate to={`/login?next=${encodeURIComponent(loc.pathname)}`} replace />;
}

export default function App() {
  return (
    <>
    <Suspense fallback={<Loading />}>
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/register" element={<Register />} />
      <Route path="/forgot" element={<ForgotPassword />} />
      <Route path="/card/:token" element={<PublicCard />} />
      <Route path="/kiosk" element={<Kiosk />} />
      <Route path="/contact" element={<Contact />} />
      <Route path="/hospital" element={<Site />} />
      <Route path="/install" element={<Install />} />
      <Route path="/opd-board/:hid" element={<OpdBoard />} />
      <Route element={<Protected><Layout /></Protected>}>
        <Route index element={<Home />} />
        <Route path="risk" element={<Risk />} />
        <Route path="reports" element={<Reports />} />
        <Route path="reports/:rid" element={<PatientReport />} />
        <Route path="chat" element={<Chat />} />
        <Route path="ai-doctors" element={<AiDoctors />} />
        <Route path="medicines" element={<Medicines />} />
        <Route path="appointments" element={<Appointments />} />
        <Route path="vitals" element={<Vitals />} />
        <Route path="emergency" element={<Emergency />} />
        <Route path="profile" element={<Profile />} />
        <Route path="analytics" element={<Analytics />} />
        <Route path="wellness" element={<Wellness />} />
        <Route path="labs" element={<Labs />} />
        <Route path="hospitals" element={<Hospitals />} />
        <Route path="blood" element={<Blood />} />
        <Route path="prescribe" element={<Prescribe />} />
        <Route path="images" element={<ImageAI />} />
        <Route path="messages" element={<Messages />} />
        <Route path="extras" element={<Extras />} />
        <Route path="ops" element={<HospitalOps />} />
        <Route path="early-warning" element={<EarlyWarning />} />
        <Route path="federated" element={<Federated />} />
        <Route path="second-opinion" element={<SecondOpinion />} />
        <Route path="call/:aid" element={<Call />} />
        <Route path="wearables" element={<Wearables />} />
        <Route path="rx-scan" element={<RxScan />} />
        <Route path="rx-verify" element={<RxVerify />} />
        <Route path="security" element={<RecordSecurity />} />
        <Route path="bills" element={<Bills />} />
        <Route path="queue" element={<Queue />} />
        <Route path="careplan" element={<CarePlan />} />
        <Route path="claims" element={<Claims />} />
        <Route path="passport" element={<Passport />} />
        <Route path="passport/:token" element={<PassportView />} />
        <Route path="passport-scan" element={<PassportScan />} />
        <Route path="site-admin" element={<SiteAdmin />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
    </Suspense>
    <ContactFab />
    </>
  );
}