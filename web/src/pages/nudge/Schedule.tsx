import { useState } from "react";
import { Link } from "react-router-dom";
import type { ScheduleEntry, Thread } from "../../lib/types/nudge";
import { dismissThread, snoozeThread } from "../../lib/api/nudge";

const TZ = "America/Los_Angeles";

const CATEGORY_COLOR: Record<string, string> = {
  pro: "#2563eb", life: "#16a34a", emo: "#db2777", routine: "#9333ea",
};

const ACK_LABEL: Record<string, { label: string; color: string }> = {
  awaiting: { label: "Awaiting reply", color: "#ca8a04" },
  acknowledged: { label: "Done", color: "#16a34a" },
  snoozed: { label: "Snoozed", color: "#9333ea" },
  firing: { label: "Reminding…", color: "#d97706" },
};

function dayKey(iso: string): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: TZ }).format(new Date(iso));  // YYYY-MM-DD
}

function dayLabel(key: string): string {
  const today = dayKey(new Date().toISOString());
  const tomorrow = dayKey(new Date(Date.now() + 86400_000).toISOString());
  const date = new Date(`${key}T12:00:00`);
  const long = new Intl.DateTimeFormat("en-US", { weekday: "long", month: "short", day: "numeric" }).format(date);
  return key === today ? `Today · ${long}` : key === tomorrow ? `Tomorrow · ${long}` : long;
}

function time(iso: string): string {
  return new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit", timeZone: TZ }).format(new Date(iso));
}

function EntryRow({ e, onRefresh }: { e: ScheduleEntry; onRefresh: () => void }) {
  const [busy, setBusy] = useState(false);
  const past = new Date(e.at).getTime() < Date.now();
  const ack = ACK_LABEL[e.ack_status];
  const canAct = !e.recurring && (e.ack_status === "pending" || e.ack_status === "awaiting");

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    try { await fn(); onRefresh(); }
    catch (err) { alert(err instanceof Error ? err.message : "Failed"); }
    finally { setBusy(false); }
  }

  return (
    <div style={{ display: "flex", gap: 12, padding: "8px 10px", borderBottom: "1px solid #f1f5f9",
      opacity: past ? 0.55 : 1, alignItems: "flex-start" }}>
      <div style={{ width: 72, flexShrink: 0, fontWeight: 600, fontSize: 14, color: "#1e293b" }}>{time(e.at)}</div>
      <div style={{ width: 4, alignSelf: "stretch", borderRadius: 2, background: CATEGORY_COLOR[e.category ?? ""] ?? "#cbd5e1" }} />
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: 14, color: "#1e293b" }}>
          {e.title}
          {e.recurring && <span title={e.cron ?? ""} style={{ marginLeft: 6 }}>🔁</span>}
          {e.shortId != null && <span style={{ marginLeft: 6, fontSize: 12, color: "#94a3b8" }}>#{e.shortId}</span>}
        </div>
        <div style={{ fontSize: 12, color: "#64748b", marginTop: 2, display: "flex", gap: 10, flexWrap: "wrap" }}>
          {e.people.length > 0 && <span>👤 {e.people.join(", ")}</span>}
          {e.remind_at && e.remind_at !== e.at && <span>⏰ remind {time(e.remind_at)}</span>}
          {ack && <span style={{ color: ack.color, fontWeight: 600 }}>{ack.label}</span>}
        </div>
      </div>
      {canAct && !past && (
        <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
          <button disabled={busy} onClick={() => void act(() => snoozeThread(e.id, 30))} style={smallBtn}>Snooze 30m</button>
          <button disabled={busy} onClick={() => { if (confirm(`Remove "${e.title}" from the schedule?`)) void act(() => dismissThread(e.id)); }}
            style={{ ...smallBtn, color: "#dc2626", borderColor: "#fecaca" }}>Remove</button>
        </div>
      )}
    </div>
  );
}

/** The schedule: threads with a time, grouped by day; below it, the newest threads without a time. */
export function ScheduleView({ entries, untimed, onRefresh }: {
  entries: ScheduleEntry[]; untimed: Thread[]; onRefresh: () => void;
}) {
  const days = new Map<string, ScheduleEntry[]>();
  for (const e of entries) {
    const k = dayKey(e.at);
    days.set(k, [...(days.get(k) ?? []), e]);
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
      <section>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", marginBottom: 6 }}>
          <h3 style={{ margin: 0, fontSize: 15 }}>Next 7 days</h3>
          <Link to="/nudge/add" style={{ fontSize: 13, color: "#6366f1" }}>+ Add to Schedule</Link>
        </div>
        {days.size === 0 && (
          <p style={{ color: "#94a3b8", fontSize: 14 }}>
            Nothing on the schedule. Tell Hippo on Telegram, e.g. "Lunch with Anna tomorrow at 12pm".
          </p>
        )}
        {[...days.entries()].map(([k, list]) => (
          <div key={k} style={{ marginBottom: 12, border: "1px solid #e5e7eb", borderRadius: 8, overflow: "hidden" }}>
            <div style={{ padding: "6px 10px", background: "#f8fafc", fontSize: 13, fontWeight: 600, color: "#475569" }}>
              {dayLabel(k)}
            </div>
            {list.map((e) => <EntryRow key={`${e.id}-${e.at}`} e={e} onRefresh={onRefresh} />)}
          </div>
        ))}
      </section>

      <section>
        <h3 style={{ margin: "0 0 6px", fontSize: 15 }}>Notes without a time</h3>
        {untimed.length === 0 && <p style={{ color: "#94a3b8", fontSize: 14 }}>None.</p>}
        {untimed.map((t) => (
          <div key={t.id} style={{ padding: "6px 10px", borderBottom: "1px solid #f1f5f9", fontSize: 14, color: "#334155" }}>
            {t.title || t.content}
            {t.shortId != null && <span style={{ marginLeft: 6, fontSize: 12, color: "#94a3b8" }}>#{t.shortId}</span>}
          </div>
        ))}
      </section>
    </div>
  );
}

const smallBtn: React.CSSProperties = {
  padding: "2px 8px", fontSize: 12, borderRadius: 4, border: "1px solid #e2e8f0", background: "white", cursor: "pointer",
};
