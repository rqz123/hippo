import { useState } from "react";
import { NavLink, useLocation, useNavigate } from "react-router-dom";

type NavChild = { label: string; path: string; adminOnly?: boolean };
type NavItem = { label: string; icon: string; path?: string; adminOnly?: boolean; children?: NavChild[] };

const NAV_ITEMS: NavItem[] = [
  { label: "OurCents", icon: "💰", children: [
    { label: "Dashboard", path: "/ourcents/dashboard" },
    { label: "Upload Receipts", path: "/ourcents/upload" },
    { label: "Receipts", path: "/ourcents/receipts" },
  ]},
  { label: "Threads", icon: "🔔", children: [
    { label: "Dashboard", path: "/nudge/dashboard" },
    { label: "Set Reminder", path: "/nudge/set-reminder" },
  ]},
  { label: "Brain", icon: "🧠", children: [
    { label: "Knowledge Graph", path: "/brain/graph" },
  ]},
  { label: "Conversations", icon: "💬", path: "/conversations", adminOnly: true },
  { label: "Settings", icon: "⚙", children: [
    { label: "Channels & AI", path: "/settings" },
    { label: "Family & Users", path: "/settings/family", adminOnly: true },
  ]},
  { label: "Logs", icon: "📋", path: "/logs", adminOnly: true },
];

const activeLinkStyle = {
  background: "#e0e7ff",
  color: "#4338ca",
  fontWeight: 600,
};

export default function Sidebar() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const isAdmin = !!localStorage.getItem("hippo_token");
  const visibleItems = NAV_ITEMS
    .filter((item) => !(item.adminOnly && !isAdmin))
    .map((item) => item.children ? { ...item, children: item.children.filter((c) => !(c.adminOnly && !isAdmin)) } : item);
  // The group of the page being shown starts open.
  const [expanded, setExpanded] = useState<Record<string, boolean>>(() => Object.fromEntries(
    NAV_ITEMS.filter((i) => i.children?.some((c) => c.path === pathname)).map((i) => [i.label, true])));
  const username = (() => {
    try {
      const raw = localStorage.getItem("hippo_user");
      return raw ? (JSON.parse(raw) as { username: string }).username : "admin";
    } catch { return "admin"; }
  })();

  function handleLogout() {
    localStorage.removeItem("hippo_token");
    localStorage.removeItem("hippo_user");
    localStorage.removeItem("ourcents_token");
    localStorage.removeItem("ourcents_user");
    navigate("/login");
  }

  return (
    <nav
      style={{
        width: 220,
        flexShrink: 0,
        borderRight: "1px solid #e2e8f0",
        display: "flex",
        flexDirection: "column",
        height: "100vh",
        background: "#f8fafc",
        padding: "1rem 0",
      }}
    >
      <div style={{ padding: "0.5rem 1.2rem 1rem", fontWeight: 700, fontSize: "1.1rem", color: "#1e293b" }}>
        Hippo
      </div>

      <div style={{ flex: 1, overflowY: "auto" }}>
        {visibleItems.map((item) =>
          item.children ? (
            <div key={item.label}>
              <div
                onClick={() => setExpanded((prev) => ({ ...prev, [item.label]: !prev[item.label] }))}
                style={{ padding: "0.5rem 1.2rem", margin: "0 0.5rem", fontSize: "0.95rem", fontWeight: 400, color: "#475569", cursor: "pointer", userSelect: "none", display: "flex", justifyContent: "space-between", alignItems: "center", borderRadius: 4 }}
              >
                <span>{item.icon} {item.label}</span>
                <span style={{ fontSize: "0.7rem", color: "#94a3b8" }}>{expanded[item.label] ? "▲" : "▼"}</span>
              </div>
              {expanded[item.label] && item.children.map((child) => (
                <NavLink
                  key={child.path}
                  to={child.path}
                  end
                  style={({ isActive }) => ({
                    display: "block",
                    padding: "0.4rem 1rem 0.4rem 3rem",
                    textDecoration: "none",
                    color: "#475569",
                    fontSize: "0.9rem",
                    borderRadius: 4,
                    margin: "0 0.5rem",
                    ...(isActive ? activeLinkStyle : {}),
                  })}
                >
                  {child.label}
                </NavLink>
              ))}
            </div>
          ) : (
            <NavLink
              key={item.path}
              to={item.path ?? "/"}
              style={({ isActive }) => ({
                display: "block",
                padding: "0.5rem 1.2rem",
                textDecoration: "none",
                color: "#475569",
                fontSize: "0.95rem",
                borderRadius: 4,
                margin: "0 0.5rem",
                ...(isActive ? activeLinkStyle : {}),
              })}
            >
              {item.icon} {item.label}
            </NavLink>
          )
        )}
      </div>

      <div style={{ padding: "1rem 1.2rem", borderTop: "1px solid #e2e8f0" }}>
        <div style={{ fontSize: "0.85rem", color: "#64748b", marginBottom: "0.5rem" }}>{username}</div>
        <button
          onClick={handleLogout}
          style={{
            width: "100%",
            padding: "0.4rem",
            background: "none",
            border: "1px solid #e2e8f0",
            borderRadius: 4,
            cursor: "pointer",
            color: "#64748b",
            fontSize: "0.85rem",
          }}
        >
          Sign out
        </button>
      </div>
    </nav>
  );
}
