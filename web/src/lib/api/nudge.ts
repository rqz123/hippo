import type { ParseResponse, Schedule, ScheduleDraft, Thread } from "../types/nudge";

const THREAD_BASE = `${window.location.protocol}//${window.location.hostname}:8002`;

function getAuthHeaders(): Record<string, string> {
  const token = localStorage.getItem("hippo_token");
  return token ? { Authorization: `Bearer ${token}` } : {};
}

function clearSessionAndRedirect() {
  localStorage.removeItem("hippo_token");
  localStorage.removeItem("hippo_user");
  localStorage.removeItem("ourcents_token");
  window.location.href = "/login";
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${THREAD_BASE}${path}`, {
    headers: { "Content-Type": "application/json", ...getAuthHeaders() },
    ...options,
  });
  if (res.status === 401) {
    clearSessionAndRedirect();
    throw new Error("Session expired");
  }
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export function parseReminder(
  input: string,
  timezone: string
): Promise<ParseResponse> {
  return request<ParseResponse>("/api/thread/parse", {
    method: "POST",
    body: JSON.stringify({ input, timezone }),
  });
}

/** The schedule: every thread with a time, from today for `days` days, sorted by time. */
export function getSchedule(days = 7): Promise<Schedule> {
  return request<Schedule>(`/api/thread/schedule?days=${days}`);
}

/** Add a time to the schedule: a thread with a trigger (Brain reminds at that time). */
export function addToSchedule(draft: ScheduleDraft, userId: string | null, remindBeforeMin = 0): Promise<Thread> {
  return request<Thread>("/api/thread/threads", {
    method: "POST",
    body: JSON.stringify({
      content: draft.title,
      title: draft.title,
      triggerSource: userId,
      source: "web",
      trigger: { fire_at: draft.fireAt ?? null, cron: draft.cronExpression ?? null, timezone: draft.timezone,
                 remind_before_min: remindBeforeMin },
    }),
  });
}

/**
 * List threads. With `userId`, only threads owned by that Hippo user
 * (triggerSource === usr_...) are returned (filtered client-side; the
 * per-user /hippo/threads endpoint is service-key only).
 */
export function listThreads(userId?: string): Promise<Thread[]> {
  return request<Thread[]>("/api/thread/threads").then((all) =>
    userId ? all.filter((t) => t.triggerSource === userId) : all
  );
}

/** Create a thread owned by an Hippo user (triggerSource = usr_...). */
export function createThread(content: string, userId: string, tags?: string[]): Promise<Thread> {
  return request<Thread>("/api/thread/threads", {
    method: "POST",
    body: JSON.stringify({ content, tags, triggerSource: userId }),
  });
}

/** Correct a thread (title, text, people). Brain re-reads it; a day or time in the text puts it on the schedule. */
export function editThread(id: string, edit: { title?: string; content?: string; people?: string[] }): Promise<Thread> {
  return request<Thread>(`/api/thread/threads/${id}`, { method: "PATCH", body: JSON.stringify(edit) });
}

export function deleteThread(id: string): Promise<void> {
  return request<void>(`/api/thread/threads/${id}`, { method: "DELETE" });
}

export function snoozeThread(id: string, minutes = 30): Promise<{ ok: boolean; fire_at: string }> {
  return request(`/api/thread/threads/${id}/snooze`, {
    method: "POST",
    body: JSON.stringify({ minutes }),
  });
}

export function dismissThread(id: string): Promise<{ ok: boolean }> {
  return request(`/api/thread/threads/${id}/dismiss`, { method: "POST" });
}

/** Fetch threads whose trigger fires within the next 24 hours. */
export function listTodayTriggers(userId?: string): Promise<Thread[]> {
  return listThreads(userId).then((threads) => {
    const now = Date.now();
    const cutoff = now + 24 * 60 * 60 * 1000;
    return threads.filter((t) => {
      const fireAt = t.trigger?.fire_at;
      if (!fireAt) return false;
      const ts = new Date(fireAt).getTime();
      return ts >= now - 60 * 60 * 1000 && ts <= cutoff; // include up to 1h past
    });
  });
}
