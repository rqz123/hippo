/**
 * Read-only view of Hippo conversations across channels (Telegram / Earshot).
 * There is no send endpoint — Hippo talks to users through the channels themselves.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import {
  HippoUser,
  CHANNEL_ICON,
  Conversation,
  Message,
  hippoUsers,
  deleteConversation,
  fetchConversations,
  fetchMessages,
  userLabel,
} from "../../lib/api/gateway";

const BACKEND_ORIGIN = `${window.location.protocol}//${window.location.hostname}:8000`;

function resolveMediaUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  if (url.startsWith("/api/media/")) return `${BACKEND_ORIGIN}${url}`;
  return url;
}

function formatListTime(iso: string): string {
  const d = new Date(iso);
  if (d.toDateString() === new Date().toDateString()) {
    return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }
  return d.toLocaleDateString([], { month: "short", day: "numeric" });
}

function formatMsgTime(iso: string): string {
  const d = new Date(iso);
  const sameDay = d.toDateString() === new Date().toDateString();
  return sameDay
    ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

function isVoice(type: string) {
  return type === "audio" || type === "voice" || type === "ptt";
}

function preview(c: Conversation): string {
  if (!c.latest_message && !c.latest_message_type) return "No messages yet";
  if (c.latest_message_type === "image") return c.latest_message ?? "📷 Image";
  if (c.latest_message_type && isVoice(c.latest_message_type)) return c.latest_message ?? "🎵 Voice";
  return c.latest_message ?? "";
}

const KIND_STYLE: Record<string, { bg: string; fg: string }> = {
  reminder: { bg: "#dcfce7", fg: "#166534" },
  nudge: { bg: "#fef3c7", fg: "#92400e" },
};

function KindBadge({ kind }: { kind: string | null }) {
  if (!kind || kind === "chat" || kind === "reply") return null;
  const st = KIND_STYLE[kind] ?? { bg: "#e0e7ff", fg: "#4338ca" };
  return (
    <span style={{ alignSelf: "flex-start", fontSize: "0.68rem", fontWeight: 600, padding: "1px 7px", borderRadius: 999, background: st.bg, color: st.fg, textTransform: "uppercase", letterSpacing: "0.05em" }}>
      {kind}
    </span>
  );
}

export default function ConversationsPage() {
  const token = localStorage.getItem("hippo_token") ?? "";
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeId, setActiveId] = useState<number | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [users, setUsers] = useState<HippoUser[]>([]);
  const [error, setError] = useState<string | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  const userById = useMemo(() => new Map(users.map((u) => [u.id, u])), [users]);

  async function loadConversations() {
    try {
      const items = await fetchConversations(token);
      setConversations(items);
      setActiveId((cur) => cur ?? items[0]?.id ?? null);
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load conversations");
    }
  }

  async function loadMessages(id: number) {
    try {
      setMessages(await fetchMessages(token, id));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load messages");
    }
  }

  useEffect(() => {
    if (!token) return;
    hippoUsers.list().then(setUsers).catch(() => {});
    void loadConversations();
  }, [token]);

  useEffect(() => {
    if (!token) return;
    if (activeId !== null) void loadMessages(activeId);
    const id = window.setInterval(() => {
      void loadConversations();
      if (activeId !== null) void loadMessages(activeId);
    }, 5000);
    return () => window.clearInterval(id);
  }, [token, activeId]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, activeId]);

  async function handleDelete(id: number) {
    if (!confirm("Delete this conversation log and all its messages?")) return;
    try {
      await deleteConversation(token, id);
      if (activeId === id) {
        setActiveId(null);
        setMessages([]);
      }
      await loadConversations();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to delete");
    }
  }

  function convTitle(c: Conversation): string {
    if (c.title) return c.title;
    if (c.user_id) return userLabel(userById.get(c.user_id) ?? { id: c.user_id, display_name: null });
    return c.chat_id;
  }

  function senderName(m: Message): string {
    if (m.direction === "outbound") return "Hippo";
    if (!m.sender_user_id) return "Unknown";
    return userLabel(userById.get(m.sender_user_id) ?? { id: m.sender_user_id, display_name: null });
  }

  const active = conversations.find((c) => c.id === activeId) ?? null;

  return (
    <main className="app-shell">
      <aside className="sidebar" style={{ display: "flex", flexDirection: "column" }}>
        <div className="sidebar-header">
          <div>
            <p className="eyebrow" style={{ color: "#64748b" }}>Read-only</p>
            <strong>Conversations</strong>
          </div>
        </div>
        <div className="conversation-list" style={{ flex: 1, overflowY: "auto" }}>
          {conversations.length === 0 && <p className="muted" style={{ color: "#94a3b8", fontSize: "0.875rem" }}>No conversations yet.</p>}
          {conversations.map((c) => (
            <div key={c.id} style={{ position: "relative", borderRadius: 12 }} className={c.id === activeId ? "conversation-item active" : "conversation-item"}>
              <button
                type="button"
                style={{ width: "100%", background: "none", border: "none", padding: 0, textAlign: "left", cursor: "pointer", color: "inherit" }}
                onClick={() => setActiveId(c.id)}
              >
                <div className="conversation-topline">
                  <strong className="conv-name">
                    <span title={c.channel}>{CHANNEL_ICON[c.channel] ?? "💬"}</span> {convTitle(c)}
                  </strong>
                  <span className="conv-time" style={{ marginRight: 18 }}>{formatListTime(c.updated_at)}</span>
                </div>
                <div className="conv-bottom">
                  <p className="conv-preview" style={{ fontSize: 11, color: "#9ca3af" }}>
                    {c.channel} · {c.chat_type}
                  </p>
                </div>
                <div className="conv-bottom">
                  <p className="conv-preview">{preview(c)}</p>
                  {c.unread_count > 0 ? <span className="unread-badge">{c.unread_count > 99 ? "99+" : c.unread_count}</span> : null}
                </div>
              </button>
              <button
                type="button"
                title="Delete conversation log"
                onClick={(e) => { e.stopPropagation(); void handleDelete(c.id); }}
                style={{ position: "absolute", top: 8, right: 8, background: "none", border: "none", color: "#d1d5db", cursor: "pointer", fontSize: 13, lineHeight: 1, padding: "2px 4px" }}
              >
                ✕
              </button>
            </div>
          ))}
        </div>
      </aside>

      <section className="chat-panel" style={{ gridTemplateRows: "auto auto 1fr" }}>
        <header className="chat-header">
          {active ? (
            <>
              <p className="eyebrow" style={{ color: "#64748b" }}>
                {CHANNEL_ICON[active.channel] ?? "💬"} {active.channel} · {active.chat_type}
              </p>
              <h1 style={{ margin: 0, fontSize: "1.4rem" }}>{convTitle(active)}</h1>
            </>
          ) : (
            <>
              <p className="eyebrow" style={{ color: "#64748b" }}>Conversations</p>
              <h1 style={{ margin: 0, fontSize: "1.4rem" }}>No conversation selected</h1>
            </>
          )}
        </header>
        <div>{error ? <p className="error-banner">{error}</p> : null}</div>
        <div className="message-list">
          {messages.map((m) => {
            const isOut = m.direction === "outbound";
            const voice = isVoice(m.message_type);
            const media = resolveMediaUrl(m.media_url);
            return (
              <div key={m.id} className={`bubble-row ${isOut ? "bubble-row--out" : "bubble-row--in"}`}>
                <div className={`bubble ${isOut ? "bubble--out" : "bubble--in"}`}>
                  <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                    <span style={{ fontSize: "0.72rem", fontWeight: 600, color: "#475569" }}>
                      {CHANNEL_ICON[m.channel] ?? ""} {senderName(m)}
                    </span>
                    <KindBadge kind={m.kind} />
                  </div>

                  {m.message_type === "image" && media ? (
                    <img className="bubble-image" src={media} alt="Image" />
                  ) : m.message_type === "image" ? (
                    <span className="bubble-media-placeholder">📷 Image (unavailable)</span>
                  ) : null}

                  {voice && media ? (
                    <div className="bubble-audio">
                      <span className="bubble-audio-icon">🎵</span>
                      <audio controls src={media} className="bubble-audio-player" />
                    </div>
                  ) : voice && !m.transcript ? (
                    <span className="bubble-media-placeholder">🎵 Voice message</span>
                  ) : null}

                  {m.body ? <p className="bubble-text">{m.body}</p> : null}

                  {m.transcript && m.message_type !== "text" ? (
                    <p className="bubble-transcript">🎙 "{m.transcript}"</p>
                  ) : null}

                  <div className="bubble-meta">
                    <span className="bubble-time">{formatMsgTime(m.created_at)}</span>
                    {isOut && m.delivery_status === "failed" ? (
                      <span className="bubble-status bubble-status--failed">!</span>
                    ) : null}
                  </div>
                </div>
              </div>
            );
          })}
          {active && messages.length === 0 && <p className="muted" style={{ color: "#94a3b8" }}>No messages.</p>}
          <div ref={bottomRef} />
        </div>
      </section>
    </main>
  );
}
