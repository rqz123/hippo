import { useEffect, useRef, useState } from "react";
import { QueueItem, QueueListing, queueReceipt, receiptQueue } from "../../lib/api/ourcents";

// Bulk upload: every photo is stored and queued at once; Hippo reads them later, one at a time,
// with the local model when it is free. Results appear in Receipts as "Pending" for review.

type Row = { key: string; name: string; size: number; state: "waiting" | "uploading" | "queued" | "duplicate" | "error"; id?: number | null; error?: string };

const ACCEPT = "image/jpeg,image/png,image/webp,image/heic,image/heif,.heic,.heif";
const PARALLEL = 2;

export default function Upload() {
  const inputRef = useRef<HTMLInputElement>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [busy, setBusy] = useState(false);
  const [queue, setQueue] = useState<QueueListing | null>(null);
  const [dragOver, setDragOver] = useState(false);

  async function refreshQueue() {
    try { setQueue(await receiptQueue()); } catch { /* shown as unknown */ }
  }

  useEffect(() => {
    void refreshQueue();
    const t = setInterval(refreshQueue, 5000);
    return () => clearInterval(t);
  }, []);

  function update(key: string, patch: Partial<Row>) {
    setRows((rs) => rs.map((r) => (r.key === key ? { ...r, ...patch } : r)));
  }

  async function uploadAll(files: File[]) {
    if (!files.length) return;
    const added: Row[] = files.map((f, i) => ({ key: `${Date.now()}-${i}-${f.name}`, name: f.name, size: f.size, state: "waiting" }));
    setRows((rs) => [...added, ...rs]);
    setBusy(true);
    let next = 0;
    async function worker() {
      while (next < files.length) {
        const i = next++;
        const key = added[i].key;
        update(key, { state: "uploading" });
        try {
          const r = await queueReceipt(files[i]);
          update(key, { state: r.status, id: r.id, name: r.filename });
        } catch (e: unknown) {
          update(key, { state: "error", error: e instanceof Error ? e.message : "Upload failed" });
        }
      }
    }
    await Promise.all(Array.from({ length: Math.min(PARALLEL, files.length) }, worker));
    setBusy(false);
    void refreshQueue();
  }

  const byId = new Map<number, QueueItem>((queue?.items ?? []).map((q) => [q.id, q]));
  const counts = queue?.counts ?? {};
  const sent = rows.filter((r) => r.state === "queued").length;
  const dup = rows.filter((r) => r.state === "duplicate").length;
  const err = rows.filter((r) => r.state === "error").length;

  return (
    <div style={{ padding: "1.5rem", maxWidth: 760 }}>
      <h2 style={{ marginTop: 0 }}>Upload Receipts</h2>
      <p style={{ color: "#64748b", fontSize: "0.9rem", marginTop: 0 }}>
        Select as many receipt photos as you like (JPG, PNG, WEBP, iPhone HEIC). They are stored right away;
        Hippo reads them one by one on this device and puts each one in <a href="/ourcents/receipts" style={{ color: "#4f46e5" }}>Receipts</a> for you to confirm.
      </p>

      <div
        onClick={() => !busy && inputRef.current?.click()}
        onDragOver={(e) => { e.preventDefault(); setDragOver(true); }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => { e.preventDefault(); setDragOver(false); if (!busy) void uploadAll(Array.from(e.dataTransfer.files)); }}
        style={{
          border: `2px dashed ${dragOver ? "#6366f1" : "#cbd5e1"}`, borderRadius: 8, padding: "2rem",
          textAlign: "center", cursor: busy ? "default" : "pointer", marginBottom: "1rem",
          background: dragOver ? "#eef2ff" : "#f8fafc", color: "#64748b",
        }}
      >
        {busy ? "Uploading…" : "Click to choose photos, or drop them here"}
      </div>
      <input ref={inputRef} type="file" multiple accept={ACCEPT} style={{ display: "none" }}
        onChange={(e) => { void uploadAll(Array.from(e.target.files ?? [])); e.target.value = ""; }} />

      {queue && (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", fontSize: "0.85rem", marginBottom: "0.75rem" }}>
          {(["queued", "reading", "done", "duplicate", "failed"] as const).map((s) => (
            <span key={s} style={{ ...chip, ...chipColor[s] }}>{label[s]}: {counts[s] ?? 0}</span>
          ))}
          {!queue.reader && (counts.queued ?? 0) > 0 && (
            <span style={{ color: "#b45309" }}>Reading is not switched on yet — photos wait in the queue.</span>
          )}
          {queue.reader && queue.waiting_for_earshot && (counts.queued ?? 0) > 0 && (
            <span style={{ color: "#b45309" }}>Earshot is in use — reading continues when it is done.</span>
          )}
        </div>
      )}

      {rows.length > 0 && (
        <>
          <div style={{ fontSize: "0.85rem", color: "#475569", marginBottom: 6 }}>
            This upload: {sent} queued · {dup} already uploaded · {err} failed · {rows.length} total
          </div>
          <div style={{ border: "1px solid #e2e8f0", borderRadius: 6, maxHeight: 420, overflowY: "auto" }}>
            {rows.map((r) => {
              const q = r.id != null ? byId.get(r.id) : undefined;
              const state = r.state === "queued" && q ? q.status : r.state;
              return (
                <div key={r.key} style={{ display: "flex", gap: 12, padding: "0.4rem 0.75rem", borderBottom: "1px solid #f1f5f9", fontSize: "0.85rem", alignItems: "center" }}>
                  <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{r.name}</span>
                  <span style={{ color: "#94a3b8", width: 70, textAlign: "right" }}>{(r.size / 1024 / 1024).toFixed(1)} MB</span>
                  <span style={{ ...chip, ...(chipColor[state] ?? chipColor.queued), width: 110, textAlign: "center" }}>
                    {label[state] ?? state}
                  </span>
                  {q?.receipt_id && <a href="/ourcents/receipts" style={{ color: "#4f46e5", fontSize: "0.8rem" }}>#{q.receipt_id}</a>}
                  {(r.error || q?.error) && <span title={r.error || q?.error || ""} style={{ color: "#dc2626" }}>⚠</span>}
                </div>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}

const label: Record<string, string> = {
  waiting: "Waiting", uploading: "Uploading", queued: "Queued", reading: "Reading",
  done: "Ready to confirm", duplicate: "Already uploaded", failed: "Failed", error: "Upload failed",
};
const chip: React.CSSProperties = { padding: "0.1rem 0.55rem", borderRadius: 999, fontWeight: 600, fontSize: "0.75rem" };
const chipColor: Record<string, React.CSSProperties> = {
  waiting: { background: "#f1f5f9", color: "#64748b" },
  uploading: { background: "#e0e7ff", color: "#3730a3" },
  queued: { background: "#f1f5f9", color: "#475569" },
  reading: { background: "#e0e7ff", color: "#3730a3" },
  done: { background: "#dcfce7", color: "#166534" },
  duplicate: { background: "#fef9c3", color: "#854d0e" },
  failed: { background: "#fee2e2", color: "#991b1b" },
  error: { background: "#fee2e2", color: "#991b1b" },
};
