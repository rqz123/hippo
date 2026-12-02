import { Fragment, useEffect, useState } from "react";
import { AIMode, AIOverview, EarshotState, HippoOverview, ChannelStatus, aiSettings, fetchOverview, knownNames } from "../lib/api/gateway";

export default function SettingsPage() {
  const isAdmin = !!localStorage.getItem("hippo_token");
  const [overview, setOverview] = useState<HippoOverview | null>(null);
  const [ai, setAi] = useState<AIOverview | null>(null);
  const [saving, setSaving] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [names, setNames] = useState("");
  const [namesNote, setNamesNote] = useState("");

  async function load() {
    setLoading(true);
    setError("");
    try {
      const [o, a] = await Promise.all([fetchOverview(), aiSettings.get()]);
      setOverview(o);
      setAi(a);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to load channel status");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (!isAdmin) return;
    void load();
    knownNames.get().then((r) => setNames(r.names.join("\n"))).catch(() => {});
    const t = setInterval(() => { aiSettings.get().then(setAi).catch(() => {}); }, 5000);  // Earshot changes live
    return () => clearInterval(t);
  }, []);

  async function setMode(feature: string, mode: AIMode) {
    setSaving(feature);
    setError("");
    try {
      setAi(await aiSettings.set(feature, mode));
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : "Failed to save");
    } finally {
      setSaving("");
    }
  }

  async function saveNames() {
    setNamesNote("Saving…");
    try {
      const r = await knownNames.set(names.split("\n"));
      setNames(r.names.join("\n"));
      setNamesNote("Saved");
    } catch (e: unknown) {
      setNamesNote(e instanceof Error ? e.message : "Failed to save");
    }
  }

  const devices = Object.entries(ai?.earshot_devices ?? {});

  const telegram = overview?.channels.telegram;
  const earshot = overview?.channels.earshot;
  const botUsername = telegram?.username ?? overview?.bot_username ?? null;

  return (
    <div style={{ padding: "1.5rem", maxWidth: 620 }}>

      <section style={sectionStyle}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
          <h3 style={{ margin: 0 }}>Channels</h3>
          <button onClick={load} disabled={loading} style={ghostBtn}>{loading ? "…" : "↺ Refresh"}</button>
        </div>
        <p style={{ color: "#64748b", fontSize: "0.9rem" }}>
          Hippo talks to your family through a Telegram bot and Earshot voice devices.
        </p>

        {!isAdmin && <p style={{ color: "#94a3b8", fontSize: "0.875rem" }}>Admin access required.</p>}
        {error && <p style={{ color: "#dc2626", fontSize: "0.875rem" }}>{error}</p>}
        {isAdmin && !overview && !error && <p style={{ color: "#64748b", fontSize: "0.875rem" }}>Loading…</p>}

        {overview && (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            <ChannelRow icon="✈️" name="Telegram" status={telegram}>
              {botUsername ? (
                <a href={`https://t.me/${botUsername}`} target="_blank" rel="noreferrer" style={{ color: "#4f46e5" }}>
                  @{botUsername}
                </a>
              ) : (
                <span style={{ color: "#94a3b8" }}>bot not configured</span>
              )}
            </ChannelRow>
            <ChannelRow icon="🎙" name="Earshot" status={earshot && { ok: earshot.ok, detail: null }}>
              <span style={{ color: "#64748b" }}>
                {devices.length ? `${devices.length} connected` : "not connected (turn on \"Connect to Hippo\" in Earshot's Settings)"}
              </span>
            </ChannelRow>
            {devices.map(([id, st]) => <EarshotCard key={id} id={id} st={st} />)}
          </div>
        )}
      </section>

      {ai && (
        <section style={sectionStyle}>
          <h3 style={{ margin: 0 }}>AI: local / cloud</h3>
          <p style={{ color: "#64748b", fontSize: "0.9rem" }}>
            Local runs on this device, so your data stays at home (more private); cloud is OpenAI.
            "Understanding &amp; answers" is the same setting as Earshot's Local/Cloud switch: a change on either side applies to both.
          </p>
          <div style={{ fontSize: "0.85rem", color: ai.local_model.ready ? "#166534" : "#b45309", marginBottom: 10 }}>
            Local model: {!ai.local_model.configured ? "EARSHOT_LLM_KEY is not set"
              : ai.local_model.ready ? `ready (Earshot · ${ai.local_model.model})`
              : ai.local_model.reachable ? "Earshot is running, model loading…" : "Earshot is not running (Hippo starts it when needed)"}
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {ai.features.map((f) => (
              <div key={f.feature} style={rowStyle}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <strong style={{ fontSize: "0.95rem" }}>{f.label}</strong>
                  {f.synced_with === "earshot" && <span style={syncBadge}>synced with Earshot</span>}
                  <div style={{ fontSize: "0.8rem", color: "#64748b", marginTop: 2 }}>
                    {f.kind === "switch" ? (f.mode === "local" ? f.local_note : f.cloud_note)
                      : f.mode === "local" ? `Local: ${f.local_note ?? ""}` : `Cloud: ${f.cloud_note ?? ""}`}
                    {!f.local_available && " (local option coming)"}
                  </div>
                </div>
                <div style={{ display: "flex" }}>
                  {f.kind === "switch" ? (["local", "cloud"] as AIMode[]).map((m) => {
                    const on = f.mode === m;
                    return (
                      <button key={m} disabled={saving === f.feature || on}
                        onClick={() => void setMode(f.feature, m)}
                        style={{ ...segBtn, ...(on ? segOn : {}),
                                 borderRadius: m === "local" ? "4px 0 0 4px" : "0 4px 4px 0" }}>
                        {m === "local" ? "Off" : "On"}
                      </button>
                    );
                  }) : (["local", "cloud"] as AIMode[]).map((m) => {
                    const available = m === "local" ? f.local_available : f.cloud_available;
                    const on = f.mode === m;
                    return (
                      <button key={m} disabled={!available || saving === f.feature || on}
                        onClick={() => void setMode(f.feature, m)}
                        style={{ ...segBtn, ...(on ? segOn : {}), opacity: available ? 1 : 0.4,
                                 borderRadius: m === "local" ? "4px 0 0 4px" : "0 4px 4px 0" }}>
                        {m === "local" ? "🔒 Local" : "☁ Cloud"}
                      </button>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
          <div style={{ marginTop: 14 }}>
            <strong style={{ fontSize: "0.95rem" }}>Names Hippo should know</strong>
            <div style={{ fontSize: "0.8rem", color: "#64748b", margin: "2px 0 6px" }}>
              Used by the cloud fix of voice messages, so a name said in English is written right. One per line, e.g.
              "Anna李 (Anna Li, the speaker's wife)". Family members are included automatically.
            </div>
            <textarea value={names} onChange={(e) => { setNames(e.target.value); setNamesNote(""); }} rows={4}
              style={{ width: "100%", boxSizing: "border-box", padding: 8, borderRadius: 6, border: "1px solid #e2e8f0", fontSize: "0.9rem" }} />
            <div style={{ display: "flex", gap: 10, alignItems: "center", marginTop: 6 }}>
              <button onClick={() => void saveNames()} style={ghostBtn}>Save names</button>
              <span style={{ fontSize: "0.8rem", color: "#64748b" }}>{namesNote}</span>
            </div>
          </div>
        </section>
      )}
    </div>
  );
}

function ChannelRow({
  icon,
  name,
  status,
  children,
}: {
  icon: string;
  name: string;
  status: ChannelStatus | undefined;
  children: React.ReactNode;
}) {
  const ok = !!status?.ok;
  return (
    <div style={{ display: "flex", gap: "0.75rem", alignItems: "flex-start", padding: "0.75rem 1rem", border: "1px solid #e2e8f0", borderRadius: 6, background: "#f8fafc" }}>
      <span style={{ fontSize: "1.2rem" }}>{icon}</span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
          <strong style={{ fontSize: "0.95rem" }}>{name}</strong>
          <span style={{
            fontSize: "0.75rem", padding: "0.05rem 0.5rem", borderRadius: 999, fontWeight: 600,
            background: !status ? "#f1f5f9" : ok ? "#dcfce7" : "#fee2e2",
            color: !status ? "#64748b" : ok ? "#166534" : "#991b1b",
          }}>
            {!status ? "not configured" : ok ? "✓ ok" : "⚠ not ok"}
          </span>
          <span style={{ fontSize: "0.875rem" }}>{children}</span>
        </div>
        {status?.detail && (
          <div style={{ fontSize: "0.8rem", color: ok ? "#64748b" : "#b91c1c", marginTop: 4, wordBreak: "break-word" }}>
            {status.detail}
          </div>
        )}
      </div>
    </div>
  );
}

const sectionStyle: React.CSSProperties = {
  background: "#fff",
  border: "1px solid #e2e8f0",
  borderRadius: 8,
  padding: "1.25rem 1.5rem",
  marginBottom: "1.5rem",
};
const ghostBtn: React.CSSProperties = {
  padding: "0.3rem 0.7rem",
  background: "none",
  border: "1px solid #e2e8f0",
  borderRadius: 4,
  cursor: "pointer",
  fontSize: "0.8rem",
  color: "#475569",
};

function EarshotCard({ id, st }: { id: string; st: EarshotState | null }) {
  const modeName = st?.mode === "conversation" ? (st.hippo ? "Conversation (with Hippo)" : "Conversation") : st?.mode === "captions" ? "Captions" : st?.mode ?? "—";
  const stateName = { running: "running", paused: "paused", ready: "idle", loading: "loading" }[st?.state ?? ""] ?? st?.state ?? "—";
  const items: [string, string][] = [
    ["Connect to Hippo", st?.hippo ? "on" : "off"],
    ["Mode", modeName],
    ["State", stateName + (st?.accepting_pushes ? " · reminders are spoken" : "")],
    ["AI", st?.answer_ai === "local" ? `🔒 Local (${st?.mt_model ?? "—"}${st?.llm_ready ? "" : ", loading"})` : "☁ Cloud"],
    ["Voice output", { off: "off", browser: "browser", local: "Kokoro on this device" }[st?.voice ?? ""] ?? st?.voice ?? "—"],
  ];
  return (
    <div style={{ ...rowStyle, flexDirection: "column", alignItems: "stretch", marginLeft: "2rem" }}>
      <div style={{ fontSize: "0.85rem", fontWeight: 600 }}>{id}</div>
      <div style={{ display: "grid", gridTemplateColumns: "auto 1fr", gap: "2px 12px", fontSize: "0.8rem", color: "#475569" }}>
        {items.map(([k, v]) => (<Fragment key={k}><span style={{ color: "#94a3b8" }}>{k}</span><span>{v}</span></Fragment>))}
      </div>
    </div>
  );
}

const rowStyle: React.CSSProperties = {
  display: "flex", gap: "0.75rem", alignItems: "center", padding: "0.6rem 0.9rem",
  border: "1px solid #e2e8f0", borderRadius: 6, background: "#f8fafc",
};
const segBtn: React.CSSProperties = {
  padding: "0.3rem 0.7rem", border: "1px solid #cbd5e1", background: "#fff", cursor: "pointer",
  fontSize: "0.8rem", color: "#475569",
};
const segOn: React.CSSProperties = { background: "#4f46e5", borderColor: "#4f46e5", color: "#fff", cursor: "default" };
const syncBadge: React.CSSProperties = {
  marginLeft: 8, fontSize: "0.7rem", padding: "0.05rem 0.45rem", borderRadius: 999, background: "#e0e7ff", color: "#3730a3",
};
