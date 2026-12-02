import { BrowserRouter, Routes, Route, Navigate, Outlet } from "react-router-dom";
import Sidebar from "./components/layout/Sidebar";
import AuthGuard from "./components/layout/AuthGuard";
import LoginPage from "./pages/LoginPage";
import ConversationsPage from "./pages/conversations/ConversationsPage";
import Dashboard from "./pages/ourcents/Dashboard";
import Upload from "./pages/ourcents/Upload";
import Receipts from "./pages/ourcents/Receipts";
import NudgeDashboard from "./pages/nudge/NudgeDashboard";
import AddToSchedule from "./pages/nudge/AddToSchedule";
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
          <Route path="/ourcents/dashboard" element={<Dashboard />} />
          <Route path="/ourcents/upload" element={<Upload />} />
          <Route path="/ourcents/receipts" element={<Receipts />} />
          <Route path="/nudge/dashboard" element={<NudgeDashboard />} />
          <Route path="/nudge/add" element={<AddToSchedule />} />
          <Route path="/nudge/set-reminder" element={<Navigate to="/nudge/add" replace />} />
          <Route path="/nudge" element={<Navigate to="/nudge/dashboard" replace />} />
          <Route path="/brain/graph" element={<GraphPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/settings/family" element={<AdminPanel />} />
          <Route path="/admin" element={<Navigate to="/settings/family" replace />} />
          <Route path="/logs" element={<LogsPage />} />
          <Route path="/" element={<Navigate to="/settings/family" replace />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
