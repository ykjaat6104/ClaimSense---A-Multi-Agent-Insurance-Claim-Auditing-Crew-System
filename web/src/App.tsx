import { lazy, Suspense, type ReactElement } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import AppShell from "./components/AppShell";
import { getToken } from "./api";

const ClaimsMgmt = lazy(() => import("./pages/ClaimsMgmt"));
const Dashboard = lazy(() => import("./pages/Dashboard"));
const Login = lazy(() => import("./pages/Login"));
const Reports = lazy(() => import("./pages/Reports"));
const Profile = lazy(() => import("./pages/Profile"));
const Results = lazy(() => import("./pages/Results"));
const ResultsList = lazy(() => import("./pages/ResultsList"));
const Signup = lazy(() => import("./pages/Signup"));

function RouteFallback() {
  return <div className="route-loading">Loading…</div>;
}

function RequireAuth({ children }: { children: ReactElement }) {
  const loc = useLocation();
  if (!getToken()) {
    return <Navigate to="/signup" replace state={{ from: loc.pathname }} />;
  }
  return children;
}

export default function App() {
  return (
    <Suspense fallback={<RouteFallback />}>
      <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/signup" element={<Signup />} />
      <Route
        element={
          <RequireAuth>
            <AppShell />
          </RequireAuth>
        }
      >
        <Route index element={<Dashboard />} />
        <Route path="claims-mgmt" element={<ClaimsMgmt />} />
        <Route path="results" element={<ResultsList />} />
        <Route path="results/:claimId" element={<Results />} />
        <Route path="reports" element={<Reports />} />
        <Route path="profile" element={<Profile />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Suspense>
  );
}
