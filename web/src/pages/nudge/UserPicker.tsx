import { useEffect, useState } from "react";
import { HippoUser, hippoUsers, userLabel } from "../../lib/api/gateway";

const STORAGE_KEY = "threads_user_id";

/**
 * Loads Hippo users and remembers which one the admin is viewing/creating threads for.
 * The selected id is the thread `triggerSource` (usr_...). "" means all users.
 */
export function useSelectedUser(opts: { allowAll: boolean }) {
  const [users, setUsers] = useState<HippoUser[]>([]);
  const [userId, setUserIdState] = useState<string>(() => localStorage.getItem(STORAGE_KEY) ?? "");

  useEffect(() => {
    hippoUsers
      .list()
      .then((list) => {
        setUsers(list);
        setUserIdState((cur) => {
          if (cur && list.some((u) => u.id === cur)) return cur;
          if (opts.allowAll) return "";
          return (list.find((u) => u.role === "admin") ?? list[0])?.id ?? "";
        });
      })
      .catch(() => {});
  }, []);

  function setUserId(id: string) {
    setUserIdState(id);
    if (id) localStorage.setItem(STORAGE_KEY, id);
    else localStorage.removeItem(STORAGE_KEY);
  }

  return { users, userId, setUserId, user: users.find((u) => u.id === userId) ?? null };
}

export function UserPicker({
  users,
  value,
  onChange,
  allowAll,
}: {
  users: HippoUser[];
  value: string;
  onChange: (id: string) => void;
  allowAll?: boolean;
}) {
  return (
    <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 13, color: "#6b7280" }}>
      User
      <select
        value={value}
        onChange={(e) => onChange(e.target.value)}
        style={{ padding: "3px 8px", fontSize: 13, borderRadius: 6, border: "1px solid #e5e7eb", background: "#fff", color: "#111827" }}
      >
        {allowAll && <option value="">All users</option>}
        {!allowAll && users.length === 0 && <option value="">— no users —</option>}
        {users.map((u) => (
          <option key={u.id} value={u.id}>{userLabel(u)}</option>
        ))}
      </select>
    </label>
  );
}
