import { hippoFamilies, fetchOurCentsToken } from "./gateway";

const OURCENTS_BASE = `${window.location.protocol}//${window.location.hostname}:8001`;

function getAuthHeaders(): Record<string, string> {
  const token = localStorage.getItem("ourcents_token");
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export interface OurCentsSession {
  access_token: string;
  user_id: number | string;
  family_id: number | string;
  family_name: string;
  /** Hippo family id this token was minted for. */
  hippo_family_id: string;
}

let pendingToken: Promise<string> | null = null;

/**
 * Obtain an OurCents JWT for an Hippo family from the gateway
 * (POST /api/hippo/ourcents-token). Uses the chosen family
 * (localStorage "ourcents_family_id") or the first family.
 */
export function refreshToken(): Promise<string> {
  if (pendingToken) return pendingToken;
  pendingToken = (async () => {
    let familyId = localStorage.getItem("ourcents_family_id") ?? "";
    if (!familyId) {
      const families = await hippoFamilies.list();
      if (families.length === 0) {
        throw new Error("No Hippo family yet — create one in Settings → Family & Users first.");
      }
      familyId = families[0].id;
    }
    const data = await fetchOurCentsToken(familyId);
    const session: OurCentsSession = { ...data, hippo_family_id: familyId };
    localStorage.setItem("ourcents_token", data.access_token);
    localStorage.setItem("ourcents_user", JSON.stringify(session));
    return data.access_token;
  })().finally(() => {
    pendingToken = null;
  });
  return pendingToken;
}

/** Switch OurCents to another Hippo family and fetch a fresh token. */
export function selectFamily(hippoFamilyId: string) {
  localStorage.setItem("ourcents_family_id", hippoFamilyId);
  localStorage.removeItem("ourcents_token");
  return refreshToken();
}

async function ensureToken(): Promise<void> {
  if (!localStorage.getItem("ourcents_token")) await refreshToken();
}

/** fetch() against OurCents with auto token fetch and a single retry on 401. */
async function authedFetch(path: string, init: RequestInit = {}, json = true): Promise<Response> {
  await ensureToken();
  const doFetch = () =>
    fetch(`${OURCENTS_BASE}${path}`, {
      ...init,
      headers: {
        ...(json ? { "Content-Type": "application/json" } : {}),
        ...getAuthHeaders(),
        ...((init.headers as Record<string, string> | undefined) ?? {}),
      },
    });
  let res = await doFetch();
  if (res.status === 401) {
    localStorage.removeItem("ourcents_token");
    await refreshToken();
    res = await doFetch();
  }
  return res;
}

async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await authedFetch(path, options);
  if (res.status === 401) {
    throw new Error("OurCents rejected the Hippo-issued token.");
  }
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `HTTP ${res.status}`);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

/** Returns the OurCents bearer token, fetching one if needed (for raw fetches like images). */
export async function getToken(): Promise<string> {
  await ensureToken();
  return localStorage.getItem("ourcents_token") ?? "";
}

export function logout() {
  localStorage.removeItem("ourcents_token");
  localStorage.removeItem("ourcents_user");
}

export function getDashboard(period = "month") {
  return request<Record<string, unknown>>(`/api/ourcents/dashboard?period=${period}`);
}

export interface StatRow { count: number; total: number }

export interface DashboardStats {
  year: number;
  month: number | null;
  include_pending: boolean;
  summary: StatRow & { average: number; unconfirmed: number; deductible: number };
  by_month: (StatRow & { month: number })[];
  by_year: (StatRow & { year: number })[];
  by_category: (StatRow & { category: string })[];
  top_stores: (StatRow & { merchant_name: string })[];
  recent: { id: number; merchant_name: string; purchase_date: string; total_amount: number; category: string; status: string }[];
  waiting_for_confirmation: number;
}

/** Totals and counts for a year, or one month of it (month = null: the whole year). */
export function getDashboardStats(year: number | null, month: number | null, includePending: boolean) {
  const q = new URLSearchParams();
  if (year) q.set("year", String(year));
  if (month) q.set("month", String(month));
  if (includePending) q.set("include_pending", "true");
  return request<DashboardStats>(`/api/ourcents/dashboard/stats?${q}`);
}

export function getDashboardSummary() {
  return request<Record<string, unknown>>("/api/ourcents/dashboard/summary");
}

export function listReceipts(params?: { status_filter?: string; days_back?: number }) {
  const qs = new URLSearchParams();
  if (params?.status_filter) qs.set("status_filter", params.status_filter);
  if (params?.days_back) qs.set("days_back", String(params.days_back));
  return request<Record<string, unknown>[]>(`/api/ourcents/receipts?${qs}`);
}

export function getReceipt(id: number) {
  return request<Record<string, unknown>>(`/api/ourcents/receipts/${id}`);
}

export async function uploadReceipt(file: File) {
  const form = new FormData();
  form.append("file", file);
  const res = await authedFetch("/api/ourcents/receipts/upload", { method: "POST", body: form }, false);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export interface QueueItem {
  id: number;
  filename: string;
  status: "queued" | "reading" | "done" | "duplicate" | "failed";
  receipt_id: number | null;
  error: string | null;
}

export interface QueueListing {
  items: QueueItem[];
  counts: Record<string, number>;
  reader: boolean;
  waiting_for_earshot?: boolean;
}

/** Bulk upload: store one photo and queue it for reading (returns at once). */
export async function queueReceipt(file: File): Promise<{ id: number | null; status: "queued" | "duplicate"; filename: string }> {
  const form = new FormData();
  form.append("file", file);
  const res = await authedFetch("/api/ourcents/receipts/queue", { method: "POST", body: form }, false);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export function receiptQueue() {
  return request<QueueListing>("/api/ourcents/receipts/queue");
}

export function confirmReceipt(id: number, body: Record<string, unknown>) {
  return request<void>(`/api/ourcents/receipts/${id}/confirm`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export interface CloudCheckResult {
  read_by: string;
  before: { merchant_name: string; purchase_date: string; total_amount: number; currency: string };
  after: { merchant_name: string; purchase_date: string; total_amount: number; currency: string };
}

/** Read a receipt again with the cloud model (the photo is sent to OpenAI). */
export function cloudCheckReceipt(id: number) {
  return request<CloudCheckResult>(`/api/ourcents/receipts/${id}/cloud-check`, { method: "POST" });
}

export function deleteReceipt(id: number) {
  return request<void>(`/api/ourcents/receipts/${id}`, { method: "DELETE" });
}

export function getRules() {
  return request<Record<string, unknown>>("/api/ourcents/settings/rules");
}
