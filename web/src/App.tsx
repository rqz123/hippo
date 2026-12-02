import { BrowserRouter, Routes, Route, Navigate, Outlet } from "react-router-dom";
import Sidebar from "./components/layout/Sidebar";
import AuthGuard from "./components/layout/AuthGuard";
import LoginPage from "./pages/LoginPage";
import ConversationsPage from "./pages/conversations/ConversationsPage";
import Dashboard from "./pages/ourcents/Dashboard";
import Upload from "./pages/ourcents/Upload";
import Receipts from "./pages/ourcents/Receipts";
import TabLayout from "./components/layout/TabLayout";
import NudgeDashboard from "./pages/nudge/NudgeDashboard";
import SettingsPage from "./pages/SettingsPage";
import LogsPage from "./pages/LogsPage";
import AdminPanel from "./pages/admin/AdminPanel";
import GraphPage from "./pages/brain/GraphPage";

function Layout() {
  return (
    <div style={{ display: "flex", height: "100vh", overflow: "hidden" }}>
      <Sidebar />
      <main style={{ flex: 1, overflowY: "auto" }}>
        <Outlet />
      </main>
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          element={
            <AuthGuard>
              <Layout />
            </AuthGuard>
          }
        >
          <Route path="/conversations" element={<ConversationsPage />} />
          <Route path="/hippo" element={<Navigate to="/conversations" replace />} />
          <Route path="/ourcents" element={<TabLayout title="OurCents" tabs={[
            { label: "Dashboard", path: "/ourcents/dashboard" },
            { label: "Receipts", path: "/ourcents/receipts" },
            { label: "Upload", path: "/ourcents/upload" },
          ]} />}>
            <Route index element={<Navigate to="/ourcents/dashboard" replace />} />
            <Route path="dashboard" element={<Dashboard />} />
            <Route path="receipts" element={<Receipts />} />
            <Route path="upload" element={<Upload />} />
          </Route>
          <Route path="/nudge/dashboard" element={<NudgeDashboard />} />
          <Route path="/nudge/add" element={<Navigate to="/nudge/dashboard" replace />} />
          <Route path="/nudge/set-reminder" element={<Navigate to="/nudge/dashboard" replace />} />
          <Route path="/nudge" element={<Navigate to="/nudge/dashboard" replace />} />
          <Route path="/brain" element={<TabLayout title="Brain" tabs={[
            { label: "Knowledge Graph", path: "/brain/graph" },
          ]} />}>
            <Route index element={<Navigate to="/brain/graph" replace />} />
            <Route path="graph" element={<GraphPage />} />
          </Route>
          <Route path="/settings" element={<TabLayout title="Settings" tabs={[
            { label: "Channels & AI", path: "/settings" },
            ...(localStorage.getItem("hippo_token") ? [{ label: "Family & Users", path: "/settings/family" }] : []),
          ]} />}>
            <Route index element={<SettingsPage />} />
            <Route path="family" element={<AdminPanel />} />
          </Route>
          <Route path="/admin" element={<Navigate to="/settings/family" replace />} />
          <Route path="/logs" element={<LogsPage />} />
          <Route path="/" element={<Navigate to="/settings/family" replace />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
