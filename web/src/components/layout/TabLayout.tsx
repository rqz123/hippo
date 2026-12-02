import { NavLink, Outlet } from "react-router-dom";

export type Tab = { label: string; path: string };

/** A section with one sidebar entry and its pages as tabs (OurCents, Brain, Settings). */
export default function TabLayout({ title, tabs }: { title: string; tabs: Tab[] }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100vh" }}>
      <div style={{ display: "flex", gap: 4, padding: "0.9rem 1.5rem 0", borderBottom: "1px solid #e5e7eb", flexShrink: 0 }}>
        <h2 style={{ margin: "0 1rem 0 0", fontSize: "1.15rem", alignSelf: "center", paddingBottom: 8 }}>{title}</h2>
        {tabs.map((t) => (
          <NavLink key={t.path} to={t.path} end style={({ isActive }) => ({
            padding: "6px 16px", fontSize: 14, textDecoration: "none", marginBottom: -1,
            borderBottom: isActive ? "2px solid #6366f1" : "2px solid transparent",
            color: isActive ? "#6366f1" : "#6b7280", fontWeight: isActive ? 600 : 400,
          })}>{t.label}</NavLink>
        ))}
      </div>
      <div style={{ flex: 1, minHeight: 0, overflow: "auto" }}>
        <Outlet />
      </div>
    </div>
  );
}
