import React, { useEffect, useState } from "react";
import { getSchedule, listThreads } from "../../lib/api/nudge";
import { UserPicker, useSelectedUser } from "./UserPicker";
import { ScheduleView } from "./Schedule";
import { ThreadList } from "./ThreadList";
import { TodayTriggers } from "./TodayTriggers";
import AddToSchedule from "./AddToSchedule";
import AddThread from "./AddThread";
import type { ScheduleEntry, Thread } from "../../lib/types/nudge";

// There is no Reminder object: a reminder is a thread with a time (trigger), and the schedule
// is the time view of those threads.
type Tab = "schedule" | "alerts" | "threads";

export default function NudgeDashboard() {
  const [tab, setTab] = useState<Tab>("schedule");
  const [allEntries, setEntries] = useState<ScheduleEntry[]>([]);
  const [allThreads, setThreads] = useState<Thread[]>([]);
  const [loading, setLoading] = useState(true);
  const [adding, setAdding] = useState<"schedule" | "thread" | null>(null);
  const { users, userId, setUserId } = useSelectedUser({ allowAll: true });

  function load() {
    return Promise.all([getSchedule(7), listThreads()])
      .then(([s, t]) => { setEntries(s.entries); setThreads(t); })
      .catch(() => {});
  }

  useEffect(() => { void load().finally(() => setLoading(false)); }, []);

  // Scope to the selected Hippo user (triggerSource = usr_...); "" = all users.
  const entries = userId ? allEntries.filter((e) => e.triggerSource === userId) : allEntries;
  const threads = userId ? allThreads.filter((t) => t.triggerSource === userId) : allThreads;
  const activeThreads = threads.filter((n) => n.status === "active");
  const untimed = activeThreads.filter((t) => !t.trigger || t.trigger.type === "none").slice(0, 10);

  // Alerts: reminders that go off in the next 24h (or went off in the last hour)
  const now = Date.now();
  const cutoff = now + 24 * 60 * 60 * 1000;
  const alerts = threads.filter((t) => {
    const fireAt = t.trigger?.fire_at;
    if (!fireAt || t.trigger?.type === "none") return false;
    const ts = new Date(fireAt).getTime();
    return ts >= now - 60 * 60 * 1000 && ts <= cutoff;
  }).sort((a, b) => new Date(a.trigger!.fire_at!).getTime() - new Date(b.trigger!.fire_at!).getTime());

  const tabLabel: Record<Tab, string> = {
    schedule: `Schedule${entries.length ? ` (${entries.length})` : ""}`,
    alerts: `Reminders today${alerts.length ? ` (${alerts.length})` : ""}`,
    threads: `Threads${activeThreads.length ? ` (${activeThreads.length})` : ""}`,
  };

  return (
    <div style={{ padding: "1.5rem" }}>
      <div style={{ maxWidth: 700 }}>
        <div style={{ marginBottom: "1.25rem", display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: 12, flexWrap: "wrap" }}>
          <div>
            <h2 style={{ margin: 0 }}>Threads</h2>
            <p style={{ margin: "4px 0 0", color: "#6b7280", fontSize: 14 }}>Your schedule and notes</p>
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <button onClick={() => setAdding(adding === "schedule" ? null : "schedule")} style={addBtn(adding === "schedule")}>+ Schedule</button>
            <button onClick={() => setAdding(adding === "thread" ? null : "thread")} style={addBtn(adding === "thread")}>+ Thread</button>
            <UserPicker users={users} value={userId} onChange={setUserId} allowAll />
          </div>
        </div>

        {adding === "schedule" && <AddToSchedule onSaved={() => void load()} onClose={() => setAdding(null)} />}
        {adding === "thread" && <AddThread onSaved={() => void load()} onClose={() => setAdding(null)} />}

        {/* Tabs */}
        <div style={{ display: "flex", gap: 4, marginBottom: "1.5rem", borderBottom: "1px solid #e5e7eb", paddingBottom: 0 }}>
          {(["schedule", "alerts", "threads"] as Tab[]).map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              style={{
                background: "none",
                border: "none",
                borderBottom: tab === t ? "2px solid #6366f1" : "2px solid transparent",
                padding: "6px 16px",
                fontSize: 14,
                fontWeight: tab === t ? 600 : 400,
                color: tab === t ? "#6366f1" : "#6b7280",
                cursor: "pointer",
                marginBottom: -1,
                borderRadius: 0,
                              }}
            >
              {tabLabel[t]}
            </button>
          ))}
        </div>

        {loading ? (
          <p style={{ color: "#9ca3af", fontSize: 14 }}>Loading…</p>
        ) : tab === "schedule" ? (
          <ScheduleView entries={entries} untimed={untimed} onRefresh={() => void load()} />
        ) : tab === "alerts" ? (
          <TodayTriggers threads={alerts} onRefresh={() => void load()} />
        ) : (
          <ThreadList threads={activeThreads} onRefresh={() => void load()} />
        )}
      </div>
    </div>
  );
}

function addBtn(active: boolean): React.CSSProperties {
  return {
    padding: "5px 12px", borderRadius: 6, fontSize: 13, fontWeight: 600, cursor: "pointer",
    border: "1px solid #6366f1", background: active ? "#6366f1" : "white", color: active ? "white" : "#4f46e5",
  };
}
