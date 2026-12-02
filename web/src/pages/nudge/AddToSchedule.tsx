import React, { useReducer, useState } from "react";
import { NudgeInput } from "./NudgeInput";
import { ParsePreview } from "./ParsePreview";
import { parseReminder, addToSchedule } from "../../lib/api/nudge";
import { userLabel } from "../../lib/api/gateway";
import { UserPicker, useSelectedUser } from "./UserPicker";
import type { ParseResponse, ScheduleDraft, Thread } from "../../lib/types/nudge";

type Phase = "idle" | "parsing" | "confirming" | "saving" | "done" | "error";

interface State {
  phase: Phase;
  parseResult: ParseResponse | null;
  lastSaved: Thread | null;
  error: string | null;
}

type Action =
  | { type: "PARSE_START" }
  | { type: "PARSE_SUCCESS"; payload: ParseResponse }
  | { type: "PARSE_ERROR"; payload: string }
  | { type: "CANCEL" }
  | { type: "SAVE_START" }
  | { type: "SAVE_SUCCESS"; payload: Thread };

function reducer(state: State, action: Action): State {
  switch (action.type) {
    case "PARSE_START": return { ...state, phase: "parsing", error: null };
    case "PARSE_SUCCESS": return { ...state, phase: "confirming", parseResult: action.payload };
    case "PARSE_ERROR": return { ...state, phase: "error", error: action.payload };
    case "CANCEL": return { ...state, phase: "idle", parseResult: null, error: null };
    case "SAVE_START": return { ...state, phase: "saving" };
    case "SAVE_SUCCESS": return { ...state, phase: "done", parseResult: null, lastSaved: action.payload };
    default: return state;
  }
}

const REMIND_OPTIONS = [
  { label: "30 min before", minutes: 30 },
  { label: "1 hour before", minutes: 60 },
  { label: "At the time", minutes: 0 },
];

/** Add a time to the schedule. It is saved as a thread with a trigger: Brain reminds at that time. */
export default function AddToSchedule({ onSaved, onClose }: { onSaved?: () => void; onClose?: () => void }) {
  const [state, dispatch] = useReducer(reducer, { phase: "idle", parseResult: null, lastSaved: null, error: null });
  const { users, userId, setUserId, user } = useSelectedUser({ allowAll: false });
  const [remindBefore, setRemindBefore] = useState(30);

  async function handleParse(input: string, timezone: string) {
    dispatch({ type: "PARSE_START" });
    try {
      const result = await parseReminder(input, timezone);
      dispatch({ type: "PARSE_SUCCESS", payload: result });
    } catch (e) { dispatch({ type: "PARSE_ERROR", payload: String(e) }); }
  }

  async function handleSave(data: ScheduleDraft) {
    dispatch({ type: "SAVE_START" });
    try {
      const saved = await addToSchedule(data, userId || null, data.cronExpression ? 0 : remindBefore);
      dispatch({ type: "SAVE_SUCCESS", payload: saved });
      onSaved?.();
    } catch (e) { dispatch({ type: "PARSE_ERROR", payload: String(e) }); }
  }

  return (
    <div style={panel}>
      <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        <div>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <h3 style={{ margin: 0, fontSize: 16 }}>New on the schedule</h3>
            {onClose && <button onClick={onClose} style={closeBtn}>×</button>}
          </div>
          <p style={{ margin: "4px 0 0", color: "#6b7280", fontSize: 14 }}>
            Write what is happening and when; Hippo reminds you
            {user && <span style={{ marginLeft: 8, color: "#6366f1" }}>· alerts → {userLabel(user)}</span>}
          </p>
          <div style={{ marginTop: 10, display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
            <UserPicker users={users} value={userId} onChange={setUserId} />
            <label style={{ fontSize: 13, color: "#475569" }}>
              Remind{" "}
              <select value={remindBefore} onChange={(e) => setRemindBefore(Number(e.target.value))}
                style={{ padding: "2px 6px", borderRadius: 4, border: "1px solid #e2e8f0" }}>
                {REMIND_OPTIONS.map((o) => <option key={o.minutes} value={o.minutes}>{o.label}</option>)}
              </select>
            </label>
          </div>
        </div>

        <NudgeInput onParse={handleParse} loading={state.phase === "parsing"} />

        {state.phase === "error" && state.error && (
          <div style={{ background: "#fef2f2", border: "1px solid #fca5a5", borderRadius: 8, padding: "10px 14px", fontSize: 13, color: "#991b1b", display: "flex", justifyContent: "space-between" }}>
            {state.error}
            <button onClick={() => dispatch({ type: "CANCEL" })} style={{ background: "none", border: "none", cursor: "pointer", fontSize: 18, color: "#991b1b" }}>×</button>
          </div>
        )}

        {(state.phase === "confirming" || state.phase === "saving") && state.parseResult && (
          <ParsePreview
            result={state.parseResult}
            onConfirm={handleSave}
            onCancel={() => dispatch({ type: "CANCEL" })}
            saving={state.phase === "saving"}
          />
        )}

        {state.phase === "done" && state.lastSaved && (
          <div style={{ background: "#f0fdf4", border: "1px solid #86efac", borderRadius: 8, padding: "10px 14px", fontSize: 13, color: "#166534", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
            <span>"{state.lastSaved.title}" added to the schedule (thread #{state.lastSaved.shortId}).</span>
            <button onClick={() => dispatch({ type: "CANCEL" })} style={{ background: "none", border: "none", cursor: "pointer", fontSize: 18, color: "#166534" }}>×</button>
          </div>
        )}
      </div>
    </div>
  );
}

export const panel: React.CSSProperties = {
  border: "1px solid #c7d2fe", background: "#f8faff", borderRadius: 10, padding: "14px 16px", marginBottom: "1.25rem",
};
export const closeBtn: React.CSSProperties = {
  background: "none", border: "none", cursor: "pointer", fontSize: 20, color: "#94a3b8", lineHeight: 1,
};
