/** What /parse understood: a time (once) or a repeating time (recurring). */
export type ReminderType = "once" | "recurring" | "event";
export interface ParsedReminder {
  title: string;
  body?: string | null;
  type: ReminderType;
  fireAt?: string | null;
  cronExpression?: string | null;
  timezone: string;
}

export interface ParseResponse {
  reminder: ParsedReminder;
  confidence: number;
  rawInterpretation: string;
  nextFireAt?: string | null;
}

export interface ThreadEntities {
  people: string[];
  places: string[];
  orgs: string[];
}

export type TriggerType = "none" | "once" | "recurring" | "geofence";
export type AckStatus =
  | "pending"
  | "firing"
  | "awaiting"
  | "acknowledged"
  | "snoozed"
  | "dismissed"
  | "expired";

export interface Trigger {
  type: TriggerType;
  fire_at?: string | null;
  /** When the planned thing happens (fire_at = when to remind). */
  event_at?: string | null;
  cron?: string | null;
  location?: string | null;
  ack_status: AckStatus;
  ack_timeout_at?: string | null;
}

export interface Thread {
  id: string;
  shortId?: number | null;
  title?: string | null;
  content: string;
  category?: "pro" | "life" | "emo" | "routine" | null;
  tags?: string[] | null;
  entities?: ThreadEntities | null;
  relatedIds?: number[] | null;
  /** Hippo user id (usr_...) that owns this item. */
  triggerSource?: string | null;
  trigger?: Trigger | null;
  snoozeCount?: number | null;
  source?: string | null;
  priority?: "high" | "normal" | "low" | null;
  status: "active" | "sleeping" | "archived";
  createdAt: string;
  updatedAt: string;
}

/** A time to add to the schedule (saved as a thread with a trigger; there is no Reminder object). */
export interface ScheduleDraft {
  title: string;
  type: ReminderType;
  fireAt?: string | null;
  cronExpression?: string | null;
  timezone: string;
}

/** One time on the schedule: a thread with a time (a repeating one appears once per time). */
export interface ScheduleEntry {
  id: string;
  shortId?: number | null;
  title: string;
  content: string;
  category?: string | null;
  people: string[];
  triggerSource?: string | null;
  ack_status: AckStatus;
  recurring: boolean;
  cron?: string | null;
  at: string;
  remind_at?: string | null;
}

export interface Schedule {
  timezone: string;
  start: string;
  end: string;
  entries: ScheduleEntry[];
}
