import { useEffect, useMemo, useState } from "react";
import {
  HippoFamily,
  HippoFamilyDetail,
  HippoOverview,
  HippoUser,
  EarshotDevice,
  EarshotPairing,
  Invite,
  hippoBootstrap,
  hippoFamilies,
  hippoInvites,
  hippoUsers,
  clearAllData,
  clearAllLogs,
  earshotDevices,
  fetchOverview,
  login as gatewayLogin,
  userLabel,
} from "../../lib/api/gateway";

// ── Shared styles ──────────────────────────────────────────────────────────────

const sectionStyle: React.CSSProperties = {
  background: "#fff",
  border: "1px solid #e2e8f0",
  borderRadius: 8,
  padding: "1.25rem 1.5rem",
  marginBottom: "1.5rem",
};
const btnStyle: React.CSSProperties = {
  padding: "0.4rem 1rem",
  background: "#4f46e5",
  color: "#fff",
  border: "none",
  borderRadius: 4,
  cursor: "pointer",
  fontSize: "0.875rem",
  whiteSpace: "nowrap",
};
const ghostBtn: React.CSSProperties = {
  padding: "0.3rem 0.7rem",
  background: "none",
  border: "1px solid #e2e8f0",
  color: "#475569",
  borderRadius: 4,
  cursor: "pointer",
  fontSize: "0.8rem",
  whiteSpace: "nowrap",
};
const dangerBtn: React.CSSProperties = {
  padding: "0.3rem 0.7rem",
  background: "none",
  border: "1px solid #fca5a5",
  color: "#dc2626",
  borderRadius: 4,
  cursor: "pointer",
  fontSize: "0.8rem",
};
const inputStyle: React.CSSProperties = {
  padding: "0.4rem 0.7rem",
  border: "1px solid #e2e8f0",
  borderRadius: 4,
  fontSize: "0.875rem",
  outline: "none",
};
const smallInput: React.CSSProperties = { ...inputStyle, fontSize: "0.8rem", padding: "0.2rem 0.5rem" };
const thStyle: React.CSSProperties = { padding: "0.4rem 0.6rem", color: "#64748b", fontWeight: 600, textAlign: "left", fontSize: "0.8rem" };
const tdStyle: React.CSSProperties = { padding: "0.5rem 0.6rem", verticalAlign: "middle", fontSize: "0.875rem" };
const errStyle: React.CSSProperties = { color: "#dc2626", fontSize: "0.875rem" };
const mutedStyle: React.CSSProperties = { color: "#94a3b8", fontSize: "0.875rem" };
const codeStyle: React.CSSProperties = { fontFamily: "monospace", fontSize: "0.8em", color: "#64748b" };
const tabBtn = (active: boolean): React.CSSProperties => ({
  padding: "0.45rem 1.2rem",
  border: "none",
  borderBottom: active ? "2px solid #4f46e5" : "2px solid transparent",
  background: "none",
  color: active ? "#4f46e5" : "#64748b",
  fontWeight: active ? 600 : 400,
  cursor: "pointer",
  fontSize: "0.95rem",
});

function errMsg(e: unknown, fallback: string) {
  return e instanceof Error ? e.message : fallback;
}

function fmtDate(iso: string | null | undefined) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

// ── Copy helpers ──────────────────────────────────────────────────────────────

async function copyText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    // Clipboard API is unavailable on plain-http origins; fall back to execCommand.
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  }
}

function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      style={ghostBtn}
      onClick={async () => {
        if (await copyText(text)) {
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        }
      }}
    >
      {copied ? "✓ Copied" : label}
    </button>
  );
}

function InviteLinkBox({ invite, prominent }: { invite: Invite; prominent?: boolean }) {
  return (
    <div style={{ padding: prominent ? "1rem" : "0.75rem", background: "#eef2ff", border: "1px solid #c7d2fe", borderRadius: 6 }}>
      <div style={{ fontSize: "0.8rem", color: "#4338ca", marginBottom: 6 }}>
        Invite for <strong>{invite.invitee_name}</strong> ({invite.role})
        {invite.expires_at ? ` · expires ${fmtDate(invite.expires_at)}` : ""}
      </div>
      <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
        <a
          href={invite.link}
          target="_blank"
          rel="noreferrer"
          style={{ fontFamily: "monospace", fontSize: prominent ? "1.05rem" : "0.875rem", color: "#312e81", wordBreak: "break-all", flex: 1 }}
        >
          {invite.link}
        </a>
        <CopyButton text={invite.link} label="Copy link" />
      </div>
    </div>
  );
}

// ── Main component ────────────────────────────────────────────────────────────

type Tab = "people" | "families" | "earshot" | "danger";

export default function AdminPanel() {
  const [overview, setOverview] = useState<HippoOverview | null>(null);
  const [error, setError] = useState("");
  const [tab, setTab] = useState<Tab>("people");

  async function refresh() {
    try {
      setOverview(await fetchOverview());
      setError("");
    } catch (e) {
      setError(errMsg(e, "Failed to load overview"));
    }
  }

  useEffect(() => { void refresh(); }, []);

  if (!localStorage.getItem("hippo_token")) {
    return <p style={{ padding: "1.5rem", color: "#94a3b8" }}>Admin access required.</p>;
  }

  return (
    <div style={{ padding: "1.5rem", maxWidth: 900 }}>
      <h2 style={{ marginTop: 0 }}>Family & Users</h2>
      {error && <p style={errStyle}>{error}</p>}
      {!overview && !error && <p style={mutedStyle}>Loading…</p>}

      {overview && !overview.initialized && <SetupCard botUsername={overview.bot_username} onRefresh={refresh} />}

      {overview && overview.initialized && (
        <>
          <div style={{ display: "flex", borderBottom: "1px solid #e2e8f0", marginBottom: "1.5rem" }}>
            <button style={tabBtn(tab === "people")} onClick={() => setTab("people")}>Users & Invites</button>
            <button style={tabBtn(tab === "families")} onClick={() => setTab("families")}>Families</button>
            <button style={tabBtn(tab === "earshot")} onClick={() => setTab("earshot")}>🎙 Earshot</button>
            <button style={{ ...tabBtn(tab === "danger"), color: tab === "danger" ? "#dc2626" : "#94a3b8" }} onClick={() => setTab("danger")}>Danger Zone</button>
          </div>

          {tab === "people" && <PeopleTab overview={overview} onRefresh={refresh} />}
          {tab === "families" && <FamiliesTab overview={overview} onRefresh={refresh} />}
          {tab === "earshot" && <EarshotTab users={overview.users} />}
          {tab === "danger" && <DangerZoneTab />}
        </>
      )}
    </div>
  );
}

// ── First-run setup ───────────────────────────────────────────────────────────

function SetupCard({ botUsername, onRefresh }: { botUsername: string | null; onRefresh: () => void }) {
  const [familyName, setFamilyName] = useState("");
  const [adminName, setAdminName] = useState("");
  const [invite, setInvite] = useState<Invite | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  // If bootstrap was already called (nobody has joined yet), show the existing admin link.
  useEffect(() => {
    hippoInvites
      .list()
      .then((list) => {
        const pending = list.find((i) => i.role === "admin" && i.status === "pending");
        if (pending) setInvite(pending);
      })
      .catch(() => {});
  }, []);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      setInvite(await hippoBootstrap({ family_name: familyName.trim(), admin_name: adminName.trim() }));
    } catch (err) {
      const msg = errMsg(err, "Bootstrap failed");
      if (msg.includes("BOOTSTRAP_ALREADY_DONE")) onRefresh();
      setError(msg);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section style={sectionStyle}>
      <h3 style={{ marginTop: 0 }}>Create your family</h3>
      {!botUsername && (
        <p style={{ color: "#92400e", fontSize: "0.875rem" }}>
          ⚠ The Telegram bot isn't configured on the gateway yet — the invite link won't work until it is.
        </p>
      )}
      <p style={{ color: "#64748b", fontSize: "0.9rem", marginTop: 0 }}>
        Name your family and yourself. You'll get a one-time Telegram link that makes you the admin.
      </p>
      <form onSubmit={handleSubmit} style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
        <input style={{ ...inputStyle, minWidth: 180 }} placeholder="Family name" value={familyName} onChange={(e) => setFamilyName(e.target.value)} required />
        <input style={{ ...inputStyle, minWidth: 160 }} placeholder="Your name" value={adminName} onChange={(e) => setAdminName(e.target.value)} required />
        <button type="submit" disabled={busy} style={btnStyle}>
          {busy ? "Creating…" : invite ? "Regenerate link" : "Create"}
        </button>
      </form>
      {error && <p style={errStyle}>{error}</p>}

      {invite && (
        <div style={{ marginTop: "1.25rem" }}>
          <p style={{ fontWeight: 600, color: "#1e293b", margin: "0 0 0.5rem" }}>
            Open this link on your phone with Telegram — you become the admin.
          </p>
          <InviteLinkBox invite={invite} prominent />
          <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", marginTop: "0.75rem" }}>
            <span style={mutedStyle}>Once you've joined, refresh to manage your family.</span>
            <button style={ghostBtn} onClick={onRefresh}>↺ Refresh</button>
          </div>
        </div>
      )}
    </section>
  );
}

// ── Users & Invites ───────────────────────────────────────────────────────────

function ChannelChips({ user, devices }: { user: HippoUser; devices: EarshotDevice[] }) {
  const chips: string[] = [];
  for (const b of user.bindings ?? []) {
    if (b.channel === "telegram") chips.push(`✈️ ${b.username ? "@" + b.username : b.address}${b.enabled ? "" : " (off)"}`);
    else if (b.channel === "earshot") chips.push(`🎙 ${b.address}${b.enabled ? "" : " (off)"}`);
  }
  for (const d of devices) {
    if (d.user_id === user.id && !chips.some((c) => c.includes(d.device_id))) chips.push(`🎙 ${d.label || d.device_id}`);
  }
  if (chips.length === 0) return <span style={{ color: "#94a3b8" }}>—</span>;
  return (
    <span style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
      {chips.map((c) => (
        <span key={c} style={{ fontSize: "0.75rem", padding: "0.1rem 0.45rem", borderRadius: 3, background: "#f1f5f9", color: "#334155" }}>{c}</span>
      ))}
    </span>
  );
}

function PeopleTab({ overview, onRefresh }: { overview: HippoOverview; onRefresh: () => void }) {
  const { users, families } = overview;
  const familyName = useMemo(() => new Map(families.map((f) => [f.id, f.name])), [families]);
  const [invites, setInvites] = useState<Invite[]>([]);
  const [devices, setDevices] = useState<EarshotDevice[]>([]);
  const [error, setError] = useState("");

  const [invFamily, setInvFamily] = useState(families[0]?.id ?? "");
  const [invName, setInvName] = useState("");
  const [invRole, setInvRole] = useState<"user" | "admin">("user");
  const [inviting, setInviting] = useState(false);
  const [newInvite, setNewInvite] = useState<Invite | null>(null);

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");

  async function loadInvites() {
    try { setInvites(await hippoInvites.list()); } catch (e) { setError(errMsg(e, "Failed to load invites")); }
  }

  useEffect(() => {
    void loadInvites();
    earshotDevices.list().then(setDevices).catch(() => {});
  }, []);

  useEffect(() => {
    if (!invFamily && families[0]) setInvFamily(families[0].id);
  }, [families]);

  async function handleInvite(e: React.FormEvent) {
    e.preventDefault();
    if (!invFamily || !invName.trim()) return;
    setInviting(true);
    setError("");
    try {
      setNewInvite(await hippoInvites.create({ family_id: invFamily, invitee_name: invName.trim(), role: invRole }));
      setInvName("");
      void loadInvites();
    } catch (err) {
      setError(errMsg(err, "Failed to create invite"));
    } finally {
      setInviting(false);
    }
  }

  async function handleRevoke(inv: Invite) {
    if (!confirm(`Revoke the invite for ${inv.invitee_name}?`)) return;
    try {
      await hippoInvites.revoke(inv.token_id);
      if (newInvite?.token_id === inv.token_id) setNewInvite(null);
      void loadInvites();
    } catch (err) {
      setError(errMsg(err, "Failed to revoke invite"));
    }
  }

  async function update(u: HippoUser, payload: Parameters<typeof hippoUsers.update>[1]) {
    setError("");
    try {
      await hippoUsers.update(u.id, payload);
      onRefresh();
    } catch (err) {
      const msg = errMsg(err, "Failed to update user");
      setError(msg.includes("LAST_ADMIN") ? "Can't demote the last admin." : msg);
    }
  }

  async function handleDelete(u: HippoUser) {
    if (!confirm(`Delete ${userLabel(u)}? This is irreversible and will erase their data.`)) return;
    setError("");
    try {
      await hippoUsers.delete(u.id);
      onRefresh();
    } catch (err) {
      const msg = errMsg(err, "Failed to delete user");
      setError(msg.includes("LAST_ADMIN") ? "Can't delete the last admin." : msg);
    }
  }

  const pending = invites.filter((i) => i.status === "pending");

  return (
    <>
      {error && <p style={errStyle}>{error}</p>}

      <section style={sectionStyle}>
        <h3 style={{ marginTop: 0 }}>Invite member</h3>
        {families.length === 0 ? (
          <p style={mutedStyle}>Create a family first (Families tab).</p>
        ) : (
          <form onSubmit={handleInvite} style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
            <select style={{ ...inputStyle, minWidth: 140 }} value={invFamily} onChange={(e) => setInvFamily(e.target.value)}>
              {families.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
            </select>
            <input style={{ ...inputStyle, minWidth: 140 }} placeholder="Name" value={invName} onChange={(e) => setInvName(e.target.value)} required />
            <select style={inputStyle} value={invRole} onChange={(e) => setInvRole(e.target.value as "user" | "admin")}>
              <option value="user">user</option>
              <option value="admin">admin</option>
            </select>
            <button type="submit" disabled={inviting} style={btnStyle}>{inviting ? "Creating…" : "Create invite"}</button>
          </form>
        )}
        {newInvite && (
          <div style={{ marginTop: "1rem" }}>
            <p style={{ fontSize: "0.875rem", color: "#334155", margin: "0 0 0.4rem" }}>
              Send this link to {newInvite.invitee_name}; opening it in Telegram joins them to the family.
            </p>
            <InviteLinkBox invite={newInvite} />
          </div>
        )}
      </section>

      <section style={sectionStyle}>
        <h3 style={{ marginTop: 0 }}>Pending invites</h3>
        {pending.length === 0 ? (
          <p style={mutedStyle}>No pending invites.</p>
        ) : (
          <table style={{ width: "100%", borderCollapse: "collapse" }}>
            <thead>
              <tr style={{ borderBottom: "1px solid #e2e8f0" }}>
                <th style={thStyle}>Name</th>
                <th style={thStyle}>Role</th>
                <th style={thStyle}>Family</th>
                <th style={thStyle}>Expires</th>
                <th style={thStyle}></th>
              </tr>
            </thead>
            <tbody>
              {pending.map((i) => (
                <tr key={i.token_id} style={{ borderBottom: "1px solid #f1f5f9" }}>
                  <td style={tdStyle}>{i.invitee_name}</td>
                  <td style={tdStyle}>{i.role}</td>
                  <td style={tdStyle}>{familyName.get(i.family_id) ?? i.family_id}</td>
                  <td style={tdStyle}>{fmtDate(i.expires_at)}</td>
                  <td style={{ ...tdStyle, display: "flex", gap: "0.4rem", justifyContent: "flex-end" }}>
                    <CopyButton text={i.link} label="Copy link" />
                    <button style={dangerBtn} onClick={() => handleRevoke(i)}>Revoke</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section style={sectionStyle}>
        <h3 style={{ marginTop: 0 }}>Users</h3>
        {users.length === 0 ? (
          <p style={mutedStyle}>No users yet.</p>
        ) : (
          <table style={{ width: "100%", borderCollapse: "collapse" }}>
            <thead>
              <tr style={{ borderBottom: "1px solid #e2e8f0" }}>
                <th style={thStyle}>Name</th>
                <th style={thStyle}>Role</th>
                <th style={thStyle}>Family</th>
                <th style={thStyle}>Channels</th>
                <th style={thStyle}></th>
              </tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.id} style={{ borderBottom: "1px solid #f1f5f9" }}>
                  <td style={tdStyle}>
                    {editingId === u.id ? (
                      <form
                        onSubmit={(e) => { e.preventDefault(); setEditingId(null); void update(u, { display_name: editName.trim() }); }}
                        style={{ display: "flex", gap: 4 }}
                      >
                        <input autoFocus style={{ ...smallInput, width: 120 }} value={editName} onChange={(e) => setEditName(e.target.value)} />
                        <button type="submit" style={ghostBtn}>Save</button>
                        <button type="button" style={ghostBtn} onClick={() => setEditingId(null)}>✕</button>
                      </form>
                    ) : (
                      <>
                        <span
                          title="Click to rename"
                          style={{ cursor: "pointer" }}
                          onClick={() => { setEditingId(u.id); setEditName(u.display_name ?? ""); }}
                        >
                          {u.display_name ?? <span style={{ color: "#94a3b8" }}>—</span>} <span style={{ color: "#cbd5e1", fontSize: "0.75rem" }}>✎</span>
                        </span>
                        <div style={codeStyle}>{u.id}</div>
                      </>
                    )}
                  </td>
                  <td style={tdStyle}>
                    <select style={smallInput} value={u.role} onChange={(e) => update(u, { role: e.target.value as "admin" | "user" })}>
                      <option value="user">user</option>
                      <option value="admin">admin</option>
                    </select>
                  </td>
                  <td style={tdStyle}>
                    <select style={smallInput} value={u.family_id ?? ""} onChange={(e) => update(u, { family_id: e.target.value || null })}>
                      <option value="">— no family —</option>
                      {families.map((f) => <option key={f.id} value={f.id}>{f.name}</option>)}
                    </select>
                  </td>
                  <td style={tdStyle}><ChannelChips user={u} devices={devices} /></td>
                  <td style={{ ...tdStyle, textAlign: "right" }}>
                    <button style={dangerBtn} onClick={() => handleDelete(u)}>Delete</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}

// ── Families ──────────────────────────────────────────────────────────────────

function FamiliesTab({ overview, onRefresh }: { overview: HippoOverview; onRefresh: () => void }) {
  const { families, users } = overview;
  const [details, setDetails] = useState<Record<string, HippoFamilyDetail>>({});
  const [error, setError] = useState("");
  const [newName, setNewName] = useState("");
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    Promise.all(families.map((f) => hippoFamilies.get(f.id).catch(() => null)))
      .then((list) => {
        const map: Record<string, HippoFamilyDetail> = {};
        list.forEach((d) => { if (d) map[d.id] = d; });
        setDetails(map);
      });
  }, [families]);

  async function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!newName.trim()) return;
    setCreating(true);
    setError("");
    try {
      await hippoFamilies.create(newName.trim());
      setNewName("");
      onRefresh();
    } catch (err) {
      setError(errMsg(err, "Failed to create family"));
    } finally {
      setCreating(false);
    }
  }

  async function handleRename(f: HippoFamily) {
    const name = prompt("New family name", f.name);
    if (!name || name.trim() === f.name) return;
    try {
      await hippoFamilies.rename(f.id, name.trim());
      onRefresh();
    } catch (err) {
      setError(errMsg(err, "Failed to rename family"));
    }
  }

  async function handleDelete(f: HippoFamily) {
    if (!confirm(`Dissolve family "${f.name}"? Members will remain but lose their family association.`)) return;
    try {
      await hippoFamilies.delete(f.id);
      onRefresh();
    } catch (err) {
      setError(errMsg(err, "Failed to dissolve family"));
    }
  }

  const unassigned = users.filter((u) => !u.family_id);

  return (
    <>
      {error && <p style={errStyle}>{error}</p>}
      <section style={sectionStyle}>
        <h3 style={{ marginTop: 0 }}>Create family</h3>
        <form onSubmit={handleCreate} style={{ display: "flex", gap: "0.5rem" }}>
          <input style={{ ...inputStyle, minWidth: 200 }} placeholder="Family name" value={newName} onChange={(e) => setNewName(e.target.value)} required />
          <button type="submit" disabled={creating} style={btnStyle}>{creating ? "Creating…" : "Create"}</button>
        </form>
      </section>

      {families.map((f) => {
        const d = details[f.id];
        const members = d?.members ?? users.filter((u) => u.family_id === f.id);
        return (
          <section key={f.id} style={sectionStyle}>
            <div style={{ display: "flex", alignItems: "center", gap: "0.5rem" }}>
              <h3 style={{ margin: 0, flex: 1 }}>
                {f.name} <span style={{ ...codeStyle, fontWeight: 400 }}>{f.id}</span>
              </h3>
              <button style={ghostBtn} onClick={() => handleRename(f)}>Rename</button>
              <button style={dangerBtn} onClick={() => handleDelete(f)}>Dissolve</button>
            </div>
            <p style={{ fontSize: "0.8rem", color: "#64748b", margin: "0.4rem 0 0.75rem" }}>
              ✈️ Telegram group: {d?.telegram_group ?? <span style={{ color: "#94a3b8" }}>not linked</span>}
            </p>
            {members.length === 0 ? (
              <p style={mutedStyle}>No members.</p>
            ) : (
              <ul style={{ margin: 0, paddingLeft: "1.2rem", fontSize: "0.875rem" }}>
                {members.map((m) => (
                  <li key={m.id}>
                    {userLabel(m)} <span style={{ color: m.role === "admin" ? "#4338ca" : "#94a3b8", fontSize: "0.8rem" }}>· {m.role}</span>
                  </li>
                ))}
              </ul>
            )}
          </section>
        );
      })}

      {unassigned.length > 0 && (
        <section style={sectionStyle}>
          <h3 style={{ marginTop: 0 }}>Without a family</h3>
          <ul style={{ margin: 0, paddingLeft: "1.2rem", fontSize: "0.875rem" }}>
            {unassigned.map((u) => <li key={u.id}>{userLabel(u)}</li>)}
          </ul>
        </section>
      )}
    </>
  );
}

// ── Earshot devices ───────────────────────────────────────────────────────────

function randomSuffix() {
  return Math.random().toString(36).slice(2, 6);
}

function EarshotTab({ users }: { users: HippoUser[] }) {
  const [devices, setDevices] = useState<EarshotDevice[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [deviceId, setDeviceId] = useState(() => `earshot-${randomSuffix()}`);
  const [ownerId, setOwnerId] = useState(users[0]?.id ?? "");
  const [label, setLabel] = useState("");
  const [pairing, setPairing] = useState(false);
  const [paired, setPaired] = useState<EarshotPairing | null>(null);

  async function load() {
    try {
      setDevices(await earshotDevices.list());
      setError("");
    } catch (e) {
      setError(errMsg(e, "Failed to load devices"));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
    const id = setInterval(load, 15000);
    return () => clearInterval(id);
  }, []);

  async function handlePair(e: React.FormEvent) {
    e.preventDefault();
    if (!deviceId.trim() || !ownerId) return;
    setPairing(true);
    setError("");
    try {
      setPaired(await earshotDevices.pair({ device_id: deviceId.trim(), user_id: ownerId, label: label.trim() || undefined }));
      setDeviceId(`earshot-${randomSuffix()}`);
      setLabel("");
      void load();
    } catch (err) {
      setError(errMsg(err, "Failed to pair device"));
    } finally {
      setPairing(false);
    }
  }

  async function patch(d: EarshotDevice, payload: Parameters<typeof earshotDevices.update>[1]) {
    try {
      await earshotDevices.update(d.device_id, payload);
      void load();
    } catch (err) {
      setError(errMsg(err, "Failed to update device"));
    }
  }

  async function handleDelete(d: EarshotDevice) {
    if (!confirm(`Remove device ${d.device_id}? Its key stops working immediately.`)) return;
    try {
      await earshotDevices.delete(d.device_id);
      if (paired?.device_id === d.device_id) setPaired(null);
      void load();
    } catch (err) {
      setError(errMsg(err, "Failed to remove device"));
    }
  }

  return (
    <>
      {error && <p style={errStyle}>{error}</p>}
      <section style={sectionStyle}>
        <h3 style={{ marginTop: 0 }}>Pair a new device</h3>
        {users.length === 0 ? (
          <p style={mutedStyle}>No users yet — a device must belong to a user.</p>
        ) : (
          <form onSubmit={handlePair} style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
            <input style={{ ...inputStyle, minWidth: 160, fontFamily: "monospace" }} placeholder="device id" value={deviceId} onChange={(e) => setDeviceId(e.target.value)} required />
            <select style={{ ...inputStyle, minWidth: 140 }} value={ownerId} onChange={(e) => setOwnerId(e.target.value)} required>
              {users.map((u) => <option key={u.id} value={u.id}>{userLabel(u)}</option>)}
            </select>
            <input style={{ ...inputStyle, minWidth: 140 }} placeholder="Label (optional)" value={label} onChange={(e) => setLabel(e.target.value)} />
            <button type="submit" disabled={pairing} style={btnStyle}>{pairing ? "Pairing…" : "Pair"}</button>
          </form>
        )}

        {paired && (
          <div style={{ marginTop: "1rem", padding: "1rem", background: "#fffbeb", border: "1px solid #fcd34d", borderRadius: 6 }}>
            <p style={{ margin: "0 0 0.5rem", fontSize: "0.875rem", color: "#92400e", fontWeight: 600 }}>
              ⚠ Paste this into <code>~/.config/earshot/.env</code> on the device. It won't be shown again.
            </p>
            <pre style={{ margin: 0, padding: "0.75rem", background: "#0f172a", color: "#e2e8f0", borderRadius: 4, fontSize: "0.8rem", overflowX: "auto" }}>
              {paired.env}
            </pre>
            <div style={{ display: "flex", gap: "0.5rem", marginTop: "0.5rem" }}>
              <CopyButton text={paired.env} label="Copy .env" />
              <button style={ghostBtn} onClick={() => setPaired(null)}>Done</button>
            </div>
          </div>
        )}
      </section>

      <section style={sectionStyle}>
        <h3 style={{ marginTop: 0 }}>Devices</h3>
        {loading ? (
          <p style={mutedStyle}>Loading…</p>
        ) : devices.length === 0 ? (
          <p style={mutedStyle}>No devices paired.</p>
        ) : (
          <table style={{ width: "100%", borderCollapse: "collapse" }}>
            <thead>
              <tr style={{ borderBottom: "1px solid #e2e8f0" }}>
                <th style={thStyle}>Device</th>
                <th style={thStyle}>Owner</th>
                <th style={thStyle}>Last seen</th>
                <th style={thStyle}>Speak pushes</th>
                <th style={thStyle}></th>
              </tr>
            </thead>
            <tbody>
              {devices.map((d) => (
                <tr key={d.device_id} style={{ borderBottom: "1px solid #f1f5f9" }}>
                  <td style={tdStyle}>
                    <span
                      title={d.online ? "online" : "offline"}
                      style={{ display: "inline-block", width: 8, height: 8, borderRadius: "50%", background: d.online ? "#22c55e" : "#cbd5e1", marginRight: 6 }}
                    />
                    {d.label || d.device_id}
                    {d.label && <div style={codeStyle}>{d.device_id}</div>}
                  </td>
                  <td style={tdStyle}>
                    <select style={smallInput} value={d.user_id} onChange={(e) => patch(d, { user_id: e.target.value })}>
                      {!users.some((u) => u.id === d.user_id) && <option value={d.user_id}>{d.user_name ?? d.user_id}</option>}
                      {users.map((u) => <option key={u.id} value={u.id}>{userLabel(u)}</option>)}
                    </select>
                  </td>
                  <td style={tdStyle}>{fmtDate(d.last_seen)}</td>
                  <td style={tdStyle}>
                    <label style={{ display: "flex", alignItems: "center", gap: 4, cursor: "pointer", fontSize: "0.8rem" }}>
                      <input type="checkbox" checked={d.speak_pushes} onChange={(e) => patch(d, { speak_pushes: e.target.checked })} />
                      {d.speak_pushes ? "on" : "off"}
                    </label>
                  </td>
                  <td style={{ ...tdStyle, textAlign: "right" }}>
                    <button style={dangerBtn} onClick={() => handleDelete(d)}>Remove</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </>
  );
}

// ── Danger Zone ───────────────────────────────────────────────────────────────

function DangerZoneTab() {
  const [confirmAction, setConfirmAction] = useState<"data" | "logs" | null>(null);
  const [password, setPassword] = useState("");
  const [clearing, setClearing] = useState(false);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  function openConfirm(action: "data" | "logs") {
    setConfirmAction(action);
    setPassword("");
    setMsg("");
    setError("");
  }

  function cancel() {
    setConfirmAction(null);
    setPassword("");
    setError("");
  }

  async function handleConfirm(e: React.FormEvent) {
    e.preventDefault();
    setClearing(true);
    setError("");
    try {
      const stored = localStorage.getItem("hippo_user");
      const username = stored ? JSON.parse(stored).username : "admin";
      await gatewayLogin({ username, password });
      if (confirmAction === "logs") {
        await clearAllLogs();
        setMsg("Done. All chat logs have been cleared.");
      } else {
        await clearAllData();
        setMsg("Done. All chat, receipts, and threads have been cleared.");
      }
      setConfirmAction(null);
      setPassword("");
    } catch (e: unknown) {
      setError(errMsg(e, "Failed"));
    } finally {
      setClearing(false);
    }
  }

  const actions: { key: "logs" | "data"; label: string; desc: string }[] = [
    {
      key: "logs",
      label: "Clear All Logs",
      desc: "Delete all chat conversations and messages. Receipts, threads, and user accounts are preserved.",
    },
    {
      key: "data",
      label: "Clear All Data",
      desc: "Delete all chat conversations, receipts, income entries, and threads from the database.",
    },
  ];

  return (
    <section style={{ ...sectionStyle, borderColor: "#fca5a5" }}>
      <h3 style={{ marginTop: 0, color: "#dc2626" }}>Danger Zone</h3>
      <p style={{ fontSize: "0.875rem", color: "#64748b", marginTop: 0 }}>
        These actions are <strong>irreversible</strong>. User accounts, families, and settings are preserved.
      </p>

      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        {actions.map((a) => (
          <div key={a.key} style={{ display: "flex", alignItems: "center", gap: "1rem", padding: "1rem", background: "#fff5f5", border: "1px solid #fecaca", borderRadius: 6 }}>
            <div style={{ flex: 1 }}>
              <div style={{ fontWeight: 600, fontSize: "0.9rem" }}>{a.label}</div>
              <div style={{ fontSize: "0.8rem", color: "#64748b", marginTop: 2 }}>{a.desc}</div>
            </div>
            {confirmAction == null && (
              <button onClick={() => openConfirm(a.key)} style={{ ...dangerBtn, padding: "0.5rem 1rem", fontWeight: 600, whiteSpace: "nowrap" }}>
                {a.label}
              </button>
            )}
          </div>
        ))}
      </div>

      {confirmAction != null && (
        <form onSubmit={handleConfirm} style={{ marginTop: "1rem", padding: "1rem", background: "#fff5f5", border: "1px solid #fecaca", borderRadius: 6 }}>
          <p style={{ margin: "0 0 0.75rem", fontSize: "0.875rem", color: "#7f1d1d", fontWeight: 600 }}>
            Re-enter your admin password to confirm
          </p>
          <div style={{ display: "flex", gap: "0.6rem", alignItems: "center" }}>
            <input type="password" autoFocus placeholder="Password" value={password} onChange={(e) => setPassword(e.target.value)} style={{ ...inputStyle, flex: 1 }} required />
            <button type="submit" disabled={clearing || !password} style={{ ...dangerBtn, padding: "0.4rem 0.9rem", fontWeight: 600 }}>
              {clearing ? "Clearing…" : "Confirm"}
            </button>
            <button type="button" onClick={cancel} style={{ ...btnStyle, background: "#64748b" }}>Cancel</button>
          </div>
          {error && <p style={{ color: "#dc2626", fontSize: "0.8rem", marginTop: "0.5rem", marginBottom: 0 }}>{error}</p>}
        </form>
      )}

      {msg && <p style={{ color: "#16a34a", fontSize: "0.875rem", marginTop: "0.75rem", marginBottom: 0 }}>{msg}</p>}
    </section>
  );
}
