import { useState } from "react";
import { createThread } from "../../lib/api/nudge";
import { UserPicker, useSelectedUser } from "./UserPicker";
import { closeBtn, panel } from "./AddToSchedule";

/** A note without a time (a thread). Something with a time goes on the schedule instead. */
export default function AddThread({ onSaved, onClose }: { onSaved?: () => void; onClose?: () => void }) {
  const { users, userId, setUserId } = useSelectedUser({ allowAll: false });
  const [text, setText] = useState("");
  const [saving, setSaving] = useState(false);
  const [note, setNote] = useState("");

  async function save() {
    if (!text.trim()) return;
    setSaving(true);
    setNote("");
    try {
      const t = await createThread(text.trim(), userId);
      setText("");
      setNote(`Saved as thread #${t.shortId ?? ""}.`);
      onSaved?.();
    } catch (e) {
      setNote(e instanceof Error ? e.message : "Failed to save");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div style={panel}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
        <h3 style={{ margin: 0, fontSize: 16 }}>New thread</h3>
        {onClose && <button onClick={onClose} style={closeBtn}>×</button>}
      </div>
      <div style={{ marginBottom: 8 }}><UserPicker users={users} value={userId} onChange={setUserId} /></div>
      <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3}
        placeholder="Something to remember, e.g. David Zhang will attend CES next year"
        style={{ width: "100%", boxSizing: "border-box", padding: 8, borderRadius: 6, border: "1px solid #e2e8f0", fontSize: 14 }} />
      <div style={{ display: "flex", gap: 10, alignItems: "center", marginTop: 8 }}>
        <button onClick={() => void save()} disabled={saving || !text.trim()}
          style={{ padding: "6px 14px", borderRadius: 6, border: "none", background: "#6366f1", color: "white", cursor: "pointer", fontSize: 14 }}>
          {saving ? "Saving…" : "Save"}
        </button>
        <span style={{ fontSize: 13, color: "#64748b" }}>{note}</span>
      </div>
    </div>
  );
}
