import { NavLink, Navigate, Route, Routes } from "react-router-dom";
import { useAuth } from "./auth";
import { LiveProvider, useLiveStatus } from "./live";
import Agents from "./pages/Agents";
import Alerts from "./pages/Alerts";
import Audit from "./pages/Audit";
import Dashboard from "./pages/Dashboard";
import Devices from "./pages/Devices";
import DeviceDetailPage from "./pages/DeviceDetail";
import Login from "./pages/Login";
import Logs from "./pages/Logs";
import Settings from "./pages/Settings";
import Assets from "./pages/Assets";
import Users from "./pages/Users";
import Websites from "./pages/Websites";

/** Company logo (322x218 source): shown at 40px tall, so it stays crisp on 2x/3x displays. */
function Logo() {
  return <img className="logo" src="/logo.png" alt="" width={59} height={40} />;
}

function LiveDot() {
  const on = useLiveStatus();
  return <span className={`live ${on ? "on" : ""}`}><i />{on ? "Live" : "Reconnecting…"}</span>;
}

function Shell() {
  const { me, logout, isAdmin } = useAuth();
  return (
    <LiveProvider>
      <div className="app">
        <aside className="side">
          <div className="brand"><Logo /> NetWatch</div>
          <nav className="nav">
            <NavLink to="/" end>Dashboard</NavLink>
            <NavLink to="/devices">Devices</NavLink>
            <NavLink to="/websites">Websites</NavLink>
            <NavLink to="/logs">Logs</NavLink>
            <NavLink to="/alerts">Alerts</NavLink>
            <NavLink to="/agents">Collectors</NavLink>
            <NavLink to="/assets">Assets</NavLink>
            {isAdmin && (
              <>
                <div className="sep">Administration</div>
                <NavLink to="/settings">Settings</NavLink>
                <NavLink to="/users">Users</NavLink>
                <NavLink to="/audit">Audit log</NavLink>
              </>
            )}
          </nav>
          <div className="side-foot">
            <div>
              <div className="who">{me!.email}</div>
              <div>{me!.role === "admin" ? "Zen IT admin · all tenants" : `Read-only · ${me!.tenant_name}`}</div>
            </div>
            <div className="toolbar" style={{ marginTop: 8 }}>
              <LiveDot />
              <button className="ghost small" onClick={logout}>Sign out</button>
            </div>
          </div>
        </aside>
        <main className="main">
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/devices" element={<Devices />} />
            <Route path="/devices/:id" element={<DeviceDetailPage />} />
            <Route path="/websites" element={<Websites />} />
            <Route path="/logs" element={<Logs />} />
            <Route path="/alerts" element={<Alerts />} />
            <Route path="/agents" element={<Agents />} />
            <Route path="/assets" element={<Assets />} />
            {isAdmin && <Route path="/settings" element={<Settings />} />}
            {isAdmin && <Route path="/users" element={<Users />} />}
            {isAdmin && <Route path="/audit" element={<Audit />} />}
            <Route path="*" element={<Navigate to="/" />} />
          </Routes>
        </main>
      </div>
    </LiveProvider>
  );
}

export default function App() {
  const { me, loading } = useAuth();
  if (loading) return <div className="empty">Loading…</div>;
  if (!me) return <Login />;
  return <Shell />;
}
