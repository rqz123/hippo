export type LoginPayload = {
  username: string;
  password: string;
};

export type Channel = "telegram" | "earshot";

export type Conversation = {
  id: number;
  channel: Channel | string;
  chat_id: string;
  chat_type: "private" | "group" | "device";
  title: string | null;
  user_id: string | null;
  family_id: string | null;
  updated_at: string;
  latest_message: string | null;
  latest_message_type: string | null;
  unread_count: number;
};

export type Message = {
  id: number;
  conversation_id: number;
  channel: Channel | string;
  external_id: string | null;
  sender_user_id: string | null;
  direction: "inbound" | "outbound";
  message_type: string;
  body: string | null;
  media_url: string | null;
  transcript: string | null;
  kind: string | null;
  delivery_status: string;
  created_at: string;
};

// Use relative path so requests go through the Vite proxy in dev and directly
// to the same-origin gateway in production.
const API_BASE = "/api";

function clearSessionAndRedirect() {
  localStorage.removeItem("hippo_token");
  localStorage.removeItem("hippo_user");
  localStorage.removeItem("ourcents_token");
  window.location.href = "/login";
}

async function apiRequest<T>(path: string, init?: RequestInit, token?: string): Promise<T> {
  const headers = new Headers(init?.headers ?? {});
  if (!(init?.body instanceof FormData)) {
    headers.set("Content-Type", "application/json");
  }
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }

  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
    credentials: "include",
  });

  if (response.status === 401) {
    clearSessionAndRedirect();
    throw new Error("Session expired");
  }

  if (!response.ok) {
    const data = await response.json().catch(() => ({ detail: "Request failed" }));
    throw new Error(data.detail ?? "Request failed");
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return response.json() as Promise<T>;
}

export async function login(payload: LoginPayload) {
  const body = new URLSearchParams();
  body.set("username", payload.username);
  body.set("password", payload.password);

  const response = await fetch(`${API_BASE}/auth/login`, {
    method: "POST",
    body,
    credentials: "include",
  });

  if (!response.ok) {
    const data = await response.json().catch(() => ({ detail: "Login failed" }));
    throw new Error(data.detail ?? "Login failed");
  }

  return response.json() as Promise<{ access_token: string; username: string }>;
}

export function fetchConversations(token: string) {
  return apiRequest<Conversation[]>("/conversations", undefined, token);
}

export function fetchMessages(token: string, conversationId: number) {
  return apiRequest<Message[]>(`/conversations/${conversationId}/messages`, undefined, token);
}

export function deleteConversation(token: string, conversationId: number) {
  return apiRequest<void>(`/conversations/${conversationId}`, { method: "DELETE" }, token);
}

// ── Hippo admin API (/api/hippo) ────────────────────────────────────────────

export type ChannelBinding = {
  channel: Channel;
  address: string;
  chat_id: string | null;
  username: string | null;
  enabled: boolean;
};

export type HippoUser = {
  id: string;
  display_name: string | null;
  role: "admin" | "user";
  family_id: string | null;
  joined_at: string | null;
  created_at: string;
  updated_at: string;
  bindings: ChannelBinding[];
};

export type HippoFamily = {
  id: string;
  name: string;
  created_by: string | null;
  created_at: string;
  updated_at: string;
};

export type HippoFamilyDetail = HippoFamily & {
  members: HippoUser[];
  telegram_group: string | null;
};

export type ChannelStatus = {
  ok: boolean;
  detail?: string | null;
  username?: string | null;
};

export type HippoOverview = {
  initialized: boolean;
  bot_username: string | null;
  channels: { telegram?: ChannelStatus; earshot?: ChannelStatus };
  families: HippoFamily[];
  users: HippoUser[];
};

export type Invite = {
  token_id: string;
  family_id: string;
  invitee_name: string;
  role: "admin" | "user";
  status: "pending" | "used" | "expired";
  link: string;
  created_at: string;
  expires_at: string | null;
  used_by_user_id: string | null;
};

export type EarshotDevice = {
  device_id: string;
  user_id: string;
  user_name: string | null;
  label: string | null;
  speak_pushes: boolean;
  online: boolean;
  last_seen: string | null;
};

export type EarshotPairing = EarshotDevice & { api_key: string; env: string };

export type OurCentsToken = {
  access_token: string;
  user_id: number | string;
  family_id: number | string;
  family_name: string;
};

function adminToken(): string {
  return localStorage.getItem("hippo_token") ?? "";
}

/** Request against /api/hippo with the admin JWT; surfaces `detail.message` / `detail.code`. */
async function hippoRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers ?? {});
  headers.set("Content-Type", "application/json");
  const token = adminToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);

  const response = await fetch(`${API_BASE}/hippo${path}`, {
    ...init,
    headers,
    credentials: "include",
  });

  if (response.status === 401) {
    clearSessionAndRedirect();
    throw new Error("Session expired");
  }
  if (!response.ok) {
    const data = await response.json().catch(() => ({ detail: "Request failed" }));
    const d = data?.detail;
    const msg =
      typeof d === "string" ? d : d?.message ?? d?.code ?? JSON.stringify(d ?? "Request failed");
    throw new Error(msg);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  body: body === undefined ? undefined : JSON.stringify(body),
});

export function fetchOverview() {
  return hippoRequest<HippoOverview>("/overview");
}

export function hippoBootstrap(payload: { family_name: string; admin_name: string }) {
  return hippoRequest<Invite>("/bootstrap", json("POST", payload));
}

export const hippoInvites = {
  list: (familyId?: string) =>
    hippoRequest<Invite[]>(familyId ? `/invites?family_id=${encodeURIComponent(familyId)}` : "/invites"),
  create: (payload: { family_id: string; invitee_name: string; role: "user" | "admin" }) =>
    hippoRequest<Invite>("/invites", json("POST", payload)),
  revoke: (tokenId: string) =>
    hippoRequest<void>(`/invites/${encodeURIComponent(tokenId)}`, json("DELETE")),
};

export const hippoUsers = {
  list: () => hippoRequest<HippoUser[]>("/users"),
  get: (userId: string) => hippoRequest<HippoUser>(`/users/${encodeURIComponent(userId)}`),
  update: (
    userId: string,
    payload: Partial<{ display_name: string; role: "admin" | "user"; family_id: string | null }>,
  ) => hippoRequest<HippoUser>(`/users/${encodeURIComponent(userId)}`, json("PATCH", payload)),
  delete: (userId: string) =>
    hippoRequest<void>(`/users/${encodeURIComponent(userId)}`, json("DELETE")),
};

export const hippoFamilies = {
  list: () => hippoRequest<HippoFamily[]>("/families"),
  create: (name: string) => hippoRequest<HippoFamily>("/families", json("POST", { name })),
  get: (id: string) => hippoRequest<HippoFamilyDetail>(`/families/${encodeURIComponent(id)}`),
  rename: (id: string, name: string) =>
    hippoRequest<HippoFamily>(`/families/${encodeURIComponent(id)}`, json("PATCH", { name })),
  delete: (id: string) => hippoRequest<void>(`/families/${encodeURIComponent(id)}`, json("DELETE")),
};

export const earshotDevices = {
  list: () => hippoRequest<EarshotDevice[]>("/earshot/devices"),
  pair: (payload: { device_id: string; user_id: string; label?: string }) =>
    hippoRequest<EarshotPairing>("/earshot/devices", json("POST", payload)),
  update: (
    deviceId: string,
    payload: Partial<{ speak_pushes: boolean; label: string; user_id: string }>,
  ) => hippoRequest<EarshotDevice>(`/earshot/devices/${encodeURIComponent(deviceId)}`, json("PATCH", payload)),
  delete: (deviceId: string) =>
    hippoRequest<void>(`/earshot/devices/${encodeURIComponent(deviceId)}`, json("DELETE")),
};

export function fetchOurCentsToken(familyId: string) {
  return hippoRequest<OurCentsToken>(
    `/ourcents-token?family_id=${encodeURIComponent(familyId)}`,
    json("POST"),
  );
}

export function clearAllData() {
  return hippoRequest<void>("/admin/clear-all-data", json("DELETE"));
}

export function clearAllLogs() {
  return hippoRequest<void>("/admin/clear-logs", json("DELETE"));
}

// ── Display helpers ───────────────────────────────────────────────────────────

export const CHANNEL_ICON: Record<string, string> = { telegram: "✈️", earshot: "🎙" };

export function userLabel(u: Pick<HippoUser, "id" | "display_name"> | null | undefined): string {
  if (!u) return "—";
  return u.display_name || u.id;
}

// ── AI settings (local / cloud per feature) + Earshot state ──────────────────

export type AIMode = "local" | "cloud";

export type AIFeature = {
  feature: string;
  label: string;
  mode: AIMode;
  changed_at: number | null;
  local_available: boolean;
  cloud_available: boolean;
  local_note: string | null;
  cloud_note: string | null;
  synced_with: string | null;
  kind?: "mode" | "switch";  // switch: local = Off, cloud = On
};

export type EarshotState = {
  hippo?: boolean;
  mode?: string;
  state?: string;
  phase?: string | null;
  accepting_pushes?: boolean;
  answer_ai?: AIMode;
  answer_tier?: string;
  cloud_available?: boolean;
  mt_model?: string;
  llm_ready?: boolean;
  voice?: string;
  voice_status?: string;
  seen?: number;
};

export type AIOverview = {
  features: AIFeature[];
  local_model: { reachable: boolean; ready: boolean; model: string | null; configured: boolean };
  earshot_devices: Record<string, EarshotState | null>;
};

/** Names the voice fix should know (the family members are added automatically). */
export const knownNames = {
  get: () => hippoRequest<{ names: string[] }>("/known-names"),
  set: (names: string[]) => hippoRequest<{ names: string[] }>("/known-names", json("PUT", { names })),
};

export const aiSettings = {
  get: () => hippoRequest<AIOverview>("/ai-settings"),
  set: (feature: string, mode: AIMode) => hippoRequest<AIOverview>("/ai-settings", json("PUT", { feature, mode })),
};
