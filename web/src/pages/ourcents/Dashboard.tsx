import React, { useEffect, useState } from "react";
import { Bar, BarChart, Cell, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { DashboardStats, getDashboardStats } from "../../lib/api/ourcents";

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const COLORS = ["#6366f1", "#22c55e", "#f59e0b", "#ef4444", "#3b82f6", "#ec4899", "#14b8a6", "#f97316", "#8b5cf6", "#64748b"];
const money = (v: number) => `$${(v ?? 0).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

function remembered<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(key);
    return raw === null ? fallback : (JSON.parse(raw) as T);
  } catch { return fallback; }
}

function remember(key: string, value: unknown) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private window */ }
}

export default function Dashboard() {
  const [year, setYear] = useState<number | null>(null);  // null = the latest year with receipts
  const [month, setMonth] = useState<number | null>(null);  // null = the whole year
  const [includePending, setIncludePending] = useState<boolean>(() => remembered("oc_dash_pending", false));
  const [data, setData] = useState<DashboardStats | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const familyName = (() => {
    try {
      const raw = localStorage.getItem("ourcents_user");
      return raw ? (JSON.parse(raw) as { family_name: string }).family_name : null;
    } catch { return null; }
  })();

  useEffect(() => {
    setLoading(true);
    setError("");
    getDashboardStats(year, month, includePending)
      .then((d) => { setData(d); if (year === null) setYear(d.year); })
      .catch((e: Error) => setError(e.message))
      .finally(() => setLoading(false));
  }, [year, month, includePending]);

  const years = Array.from(new Set([new Date().getFullYear(), ...(data?.by_year ?? []).map((y) => y.year)])).sort();
  const shownYear = year ?? data?.year ?? new Date().getFullYear();
  const period = month ? `${MONTHS[month - 1]} ${shownYear}` : String(shownYear);
  const s = data?.summary;

  return (
    <div style={{ padding: "1.5rem", maxWidth: 1100 }}>
      <div style={{ display: "flex", alignItems: "center", gap: "1rem", marginBottom: "1rem", flexWrap: "wrap" }}>
        <h2 style={{ margin: 0 }}>Dashboard</h2>
        {familyName && <span style={chip}>{familyName}</span>}
      </div>

      {/* ── Time: year arrows + month buttons ─────────────────── */}
      <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap", marginBottom: "0.75rem" }}>
        <div style={{ display: "flex", alignItems: "center", border: "1px solid #e2e8f0", borderRadius: 6 }}>
          <button style={arrowBtn} disabled={shownYear <= years[0]} onClick={() => { setYear(shownYear - 1); setMonth(null); }}>‹</button>
          <strong style={{ padding: "0 10px", fontSize: 15 }}>{shownYear}</strong>
          <button style={arrowBtn} disabled={shownYear >= years[years.length - 1]} onClick={() => { setYear(shownYear + 1); setMonth(null); }}>›</button>
        </div>
        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
          <MonthBtn label="Whole year" active={month === null} onClick={() => setMonth(null)} />
          {MONTHS.map((m, i) => {
            const count = data?.by_month[i]?.count ?? 0;
            return <MonthBtn key={m} label={m} count={count} active={month === i + 1} onClick={() => setMonth(i + 1)} />;
          })}
        </div>
      </div>
      <label style={{ display: "inline-flex", gap: 6, alignItems: "center", fontSize: 13, color: "#475569", marginBottom: "1.25rem" }}>
        <input type="checkbox" checked={includePending}
          onChange={(e) => { setIncludePending(e.target.checked); remember("oc_dash_pending", e.target.checked); }} />
        Include receipts not yet confirmed
        {data && data.waiting_for_confirmation > 0 && (
          <span style={{ color: "#b45309" }}>({data.waiting_for_confirmation} waiting for confirmation)</span>
        )}
      </label>

      {error && <p style={{ color: "#dc2626" }}>{error}</p>}
      {loading && !data && <p>Loading…</p>}

      {data && s && (
        <div style={{ opacity: loading ? 0.6 : 1 }}>
          {/* ── Summary ─────────────────────────────────────────── */}
          <div style={{ display: "flex", gap: "1rem", marginBottom: "1.5rem", flexWrap: "wrap" }}>
            <StatCard label={`Spent · ${period}`} value={money(s.total)} />
            <StatCard label="Receipts" value={String(s.count)}
              note={s.unconfirmed ? `${s.unconfirmed} not confirmed` : undefined} />
            <StatCard label="Average receipt" value={money(s.average)} />
            <StatCard label="Deductible" value={money(s.deductible)} />
          </div>

          <div style={{ display: "flex", gap: "2rem", flexWrap: "wrap", marginBottom: "1.5rem" }}>
            {/* ── Per month ──────────────────────────────────────── */}
            <section style={{ flex: 3, minWidth: 320 }}>
              <h3 style={h3}>Per month · {shownYear}</h3>
              <ResponsiveContainer width="100%" height={220}>
                <BarChart data={data.by_month.map((m) => ({ ...m, name: MONTHS[m.month - 1] }))}>
                  <XAxis dataKey="name" tick={{ fontSize: 12 }} />
                  <YAxis tick={{ fontSize: 12 }} width={50} />
                  <Tooltip formatter={(v: number, _n, item) => [`${money(v)} · ${item.payload.count} receipt(s)`, "Spent"]} />
                  <Bar dataKey="total" cursor="pointer" onClick={(d: { month?: number; payload?: { month: number } }) => setMonth(d.month ?? d.payload?.month ?? null)}>
                    {data.by_month.map((m) => <Cell key={m.month} fill={month === m.month ? "#4338ca" : "#a5b4fc"} />)}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
              <div style={{ fontSize: 12, color: "#94a3b8" }}>Click a month to see it.</div>
            </section>

            {/* ── Per year ───────────────────────────────────────── */}
            <section style={{ flex: 1, minWidth: 220 }}>
              <h3 style={h3}>Per year</h3>
              <Table head={["Year", "Receipts", "Spent"]} rows={data.by_year.map((y) => [
                <button key="y" style={linkBtn} onClick={() => { setYear(y.year); setMonth(null); }}>{y.year}</button>,
                y.count, money(y.total)])} />
            </section>
          </div>

          <div style={{ display: "flex", gap: "2rem", flexWrap: "wrap", marginBottom: "1.5rem" }}>
            {/* ── Categories ─────────────────────────────────────── */}
            <section style={{ flex: 1, minWidth: 300 }}>
              <h3 style={h3}>By category · {period}</h3>
              {data.by_category.length === 0 ? <Empty /> : (
                <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
                  <ResponsiveContainer width={180} height={180}>
                    <PieChart>
                      <Pie data={data.by_category} dataKey="total" nameKey="category" outerRadius={80}>
                        {data.by_category.map((_, i) => <Cell key={i} fill={COLORS[i % COLORS.length]} />)}
                      </Pie>
                      <Tooltip formatter={(v: number) => money(v)} />
                    </PieChart>
                  </ResponsiveContainer>
                  <div style={{ flex: 1, minWidth: 200 }}>
                    <Table head={["Category", "Receipts", "Spent", "%"]} rows={data.by_category.map((c, i) => [
                      <span key="c"><span style={{ ...dot, background: COLORS[i % COLORS.length] }} />{cap(c.category)}</span>,
                      c.count, money(c.total), s.total ? `${Math.round((c.total / s.total) * 100)}%` : "–"])} />
                  </div>
                </div>
              )}
            </section>

            {/* ── Stores ─────────────────────────────────────────── */}
            <section style={{ flex: 1, minWidth: 280 }}>
              <h3 style={h3}>Top stores · {period}</h3>
              {data.top_stores.length === 0 ? <Empty /> : (
                <Table head={["Store", "Receipts", "Spent"]} rows={data.top_stores.map((t) => [t.merchant_name, t.count, money(t.total)])} />
              )}
            </section>
          </div>

          {/* ── Receipts ─────────────────────────────────────────── */}
          <section>
            <h3 style={h3}>Latest receipts · {period}</h3>
            {data.recent.length === 0 ? <Empty /> : (
              <Table head={["Date", "Store", "Category", "Amount", ""]} rows={data.recent.map((r) => [
                r.purchase_date?.slice(0, 10), r.merchant_name, cap(r.category), money(r.total_amount),
                r.status === "confirmed" ? "" : <span key="p" style={{ color: "#b45309", fontSize: 12 }}>not confirmed</span>])} />
            )}
          </section>
        </div>
      )}
    </div>
  );
}

function MonthBtn({ label, count, active, onClick }: { label: string; count?: number; active: boolean; onClick: () => void }) {
  return (
    <button onClick={onClick} style={{
      padding: "4px 9px", borderRadius: 6, cursor: "pointer", fontSize: 13, lineHeight: 1.2,
      border: `1px solid ${active ? "#6366f1" : "#e2e8f0"}`, background: active ? "#6366f1" : "white",
      color: active ? "white" : count === 0 ? "#cbd5e1" : "#334155", fontWeight: active ? 600 : 400,
    }}>
      {label}
      {count !== undefined && count > 0 && <div style={{ fontSize: 10, opacity: 0.8 }}>{count}</div>}
    </button>
  );
}

function Table({ head, rows }: { head: string[]; rows: React.ReactNode[][] }) {
  return (
    <table style={{ width: "100%", borderCollapse: "collapse", fontSize: "0.88rem" }}>
      <thead>
        <tr style={{ background: "#f1f5f9" }}>
          {head.map((h, i) => <th key={i} style={{ ...th, textAlign: i === 0 ? "left" : "right" }}>{h}</th>)}
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => (
          <tr key={i} style={{ borderBottom: "1px solid #e2e8f0" }}>
            {r.map((c, j) => <td key={j} style={{ ...td, textAlign: j === 0 ? "left" : "right" }}>{c}</td>)}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function StatCard({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div style={{ padding: "0.9rem 1.3rem", background: "#f8f9fa", borderRadius: 8, border: "1px solid #e2e8f0", minWidth: 150 }}>
      <div style={{ fontSize: "0.82rem", color: "#64748b" }}>{label}</div>
      <div style={{ fontSize: "1.45rem", fontWeight: 700 }}>{value}</div>
      {note && <div style={{ fontSize: "0.75rem", color: "#b45309" }}>{note}</div>}
    </div>
  );
}

function Empty() {
  return <p style={{ color: "#94a3b8", fontSize: 14 }}>No receipts in this period.</p>;
}

const chip: React.CSSProperties = { fontSize: 13, color: "#6b7280", background: "#f3f4f6", padding: "2px 10px", borderRadius: 99 };
const arrowBtn: React.CSSProperties = { border: "none", background: "none", cursor: "pointer", fontSize: 18, padding: "2px 10px", color: "#475569" };
const linkBtn: React.CSSProperties = { border: "none", background: "none", padding: 0, color: "#4f46e5", cursor: "pointer", fontSize: "0.88rem" };
const h3: React.CSSProperties = { margin: "0 0 8px", fontSize: 15 };
const th: React.CSSProperties = { padding: "0.4rem 0.6rem", fontWeight: 600, color: "#475569" };
const td: React.CSSProperties = { padding: "0.4rem 0.6rem", color: "#1e293b" };
const dot: React.CSSProperties = { display: "inline-block", width: 8, height: 8, borderRadius: 4, marginRight: 6 };
