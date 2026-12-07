/**
 * Durable state on a local SQLite file via Node's built-in `node:sqlite`.
 *
 * Implements the same StateStore contract the Cloudflare worker uses (see
 * src/state/store.ts), so the send pipeline, suppression rules, delivery
 * ledger, daily budget, runtime toggles and run log all behave identically —
 * but the data lives in a file you own instead of D1.
 */

import { DatabaseSync } from "node:sqlite";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import type { RuntimeConfig } from "../src/config.ts";
import type { SheetLead } from "../src/integrations/google-sheets.ts";
import type {
  RunObservation,
  StateStore,
  SuppressionEntry,
  SuppressionReason,
} from "../src/state/store.ts";
import { normalizeEmail } from "../src/lib/util.ts";

const SCHEMA = [
  `CREATE TABLE IF NOT EXISTS suppressions (
     email TEXT PRIMARY KEY,
     reason TEXT NOT NULL,
     created_at TEXT NOT NULL
   )`,
  `CREATE TABLE IF NOT EXISTS deliveries (
     email TEXT PRIMARY KEY,
     run_date TEXT NOT NULL,
     gmail_message_id TEXT NOT NULL,
     created_at TEXT NOT NULL
   )`,
  `CREATE TABLE IF NOT EXISTS daily_sends (
     run_date TEXT PRIMARY KEY,
     sent INTEGER NOT NULL
   )`,
  `CREATE TABLE IF NOT EXISTS runtime_config (
     key TEXT PRIMARY KEY,
     value TEXT NOT NULL,
     updated_at TEXT NOT NULL
   )`,
  `CREATE TABLE IF NOT EXISTS run_log (
     id INTEGER PRIMARY KEY AUTOINCREMENT,
     at TEXT NOT NULL,
     run_date TEXT NOT NULL,
     payload TEXT NOT NULL
   )`,
  `CREATE INDEX IF NOT EXISTS run_log_at ON run_log (at)`,
    `CREATE TABLE IF NOT EXISTS leads (
     id INTEGER PRIMARY KEY AUTOINCREMENT,
     business_name TEXT NOT NULL,
     email TEXT,
     city TEXT NOT NULL,
     business_type TEXT,
     rating REAL,
     source_url TEXT,
     email_sent TEXT NOT NULL DEFAULT 'No',
     date_contacted TEXT,
     reply_status TEXT NOT NULL DEFAULT 'none',
     regional_language TEXT,
     follow_up_date TEXT,
     unique_id TEXT NOT NULL,
     created_at TEXT NOT NULL
   )`,
  `CREATE UNIQUE INDEX IF NOT EXISTS leads_unique ON leads (unique_id)`,
  `CREATE INDEX IF NOT EXISTS leads_email ON leads (email)`,
  `CREATE TABLE IF NOT EXISTS daily_runs (
     id INTEGER PRIMARY KEY AUTOINCREMENT,
     run_date TEXT NOT NULL,
     leads_target INTEGER NOT NULL,
     leads_emailed INTEGER NOT NULL,
     cities_covered TEXT,
     notes TEXT,
     created_at TEXT NOT NULL
   )`,
];

const RUNTIME_CONFIG_KEY = "pipeline";
const RUN_LOG_LIMIT = 100;

type Row = Record<string, unknown>;

export class SqliteStore implements StateStore {
  private readonly db: DatabaseSync;

  constructor(path: string) {
    const file = path === ":memory:" ? ":memory:" : resolve(path);
    if (file !== ":memory:") mkdirSync(dirname(file), { recursive: true });
    this.db = new DatabaseSync(file);
    // WAL keeps a read (dashboard) from blocking a run, and survives restarts.
    if (file !== ":memory:") this.db.exec("PRAGMA journal_mode = WAL");
    this.db.exec("PRAGMA foreign_keys = ON");
    this.db.exec("PRAGMA busy_timeout = 5000");
    for (const statement of SCHEMA) this.db.exec(statement);
  }

  close(): void {
    this.db.close();
  }

  async addSuppression(email: string, reason: SuppressionReason): Promise<void> {
    this.db
      .prepare(
        "INSERT INTO suppressions (email, reason, created_at) VALUES (?, ?, ?) ON CONFLICT(email) DO NOTHING"
      )
      .run(normalizeEmail(email), reason, new Date().toISOString());
  }

  async isSuppressed(email: string): Promise<boolean> {
    const row = this.db
      .prepare("SELECT 1 AS hit FROM suppressions WHERE email = ? LIMIT 1")
      .get(normalizeEmail(email));
    return Boolean(row);
  }

  async listSuppressions(limit = 200): Promise<SuppressionEntry[]> {
    const rows = this.db
      .prepare("SELECT email, reason, created_at FROM suppressions ORDER BY created_at DESC LIMIT ?")
      .all(limit) as Row[];
    return rows.map((row) => ({
      email: String(row.email),
      reason: row.reason as SuppressionReason,
      createdAt: String(row.created_at),
    }));
  }

  async hasDelivery(email: string): Promise<boolean> {
    const row = this.db
      .prepare("SELECT 1 AS hit FROM deliveries WHERE email = ? LIMIT 1")
      .get(normalizeEmail(email));
    return Boolean(row);
  }

  async recordDelivery(email: string, runDate: string, messageId: string): Promise<void> {
    this.db
      .prepare(
        "INSERT INTO deliveries (email, run_date, gmail_message_id, created_at) VALUES (?, ?, ?, ?) ON CONFLICT(email) DO NOTHING"
      )
      .run(normalizeEmail(email), runDate, messageId, new Date().toISOString());
  }

  /** Conditional upsert: only takes a slot while today's count is below the cap. */
  async reserveDailySend(runDate: string, cap: number): Promise<boolean> {
    const info = this.db
      .prepare(
        `INSERT INTO daily_sends (run_date, sent) VALUES (?, 1)
         ON CONFLICT(run_date) DO UPDATE SET sent = sent + 1 WHERE sent < ?`
      )
      .run(runDate, cap);
    return Number(info.changes) > 0;
  }

  async releaseDailySend(runDate: string): Promise<void> {
    this.db
      .prepare("UPDATE daily_sends SET sent = sent - 1 WHERE run_date = ? AND sent > 0")
      .run(runDate);
  }

  async appendRunObservation(observation: RunObservation): Promise<void> {
    this.db
      .prepare("INSERT INTO run_log (at, run_date, payload) VALUES (?, ?, ?)")
      .run(observation.at, observation.runDate, JSON.stringify(observation));
    this.db
      .prepare(`DELETE FROM run_log WHERE id NOT IN (SELECT id FROM run_log ORDER BY id DESC LIMIT ${RUN_LOG_LIMIT})`)
      .run();
  }

  async listRunObservations(limit = 50): Promise<RunObservation[]> {
    const rows = this.db
      .prepare("SELECT payload FROM run_log ORDER BY id DESC LIMIT ?")
      .all(limit) as Row[];
    return rows.flatMap((row) => {
      try {
        return [JSON.parse(String(row.payload)) as RunObservation];
      } catch {
        return [];
      }
    });
  }

  async getRuntimeConfig(): Promise<Partial<RuntimeConfig>> {
    const row = this.db
      .prepare("SELECT value FROM runtime_config WHERE key = ?")
      .get(RUNTIME_CONFIG_KEY) as Row | undefined;
    if (!row) return {};
    try {
      return JSON.parse(String(row.value)) as Partial<RuntimeConfig>;
    } catch {
      return {};
    }
  }

  async setRuntimeConfig(patch: Partial<RuntimeConfig>): Promise<Partial<RuntimeConfig>> {
    const next = { ...(await this.getRuntimeConfig()), ...patch };
    this.db
      .prepare(
        "INSERT INTO runtime_config (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
      )
      .run(RUNTIME_CONFIG_KEY, JSON.stringify(next), new Date().toISOString());
    return next;
  }

  // ---- Leads: the local replacement for the Google Sheet ----

  listLeads(limit = 1000): SheetLead[] {
    const rows = this.db
      .prepare(
        `SELECT * FROM leads ORDER BY id DESC LIMIT ?`
      )
      .all(limit) as Row[];
    return rows.map((row) => ({
      businessName: String(row.business_name),
      email: row.email ? String(row.email) : "",
      city: String(row.city),
      businessType: row.business_type ? String(row.business_type) : undefined,
      rating: row.rating === null ? undefined : Number(row.rating),
      sourceUrl: row.source_url ? String(row.source_url) : undefined,
      emailSent: String(row.email_sent).toLowerCase() === "yes" ? 1 : 0,
      dateContacted: row.date_contacted ? String(row.date_contacted) : "",
      regionalLanguage: row.regional_language ? String(row.regional_language) : "",
      replyStatus: (row.reply_status as SheetLead["replyStatus"]) ?? "none",
      followUpDate: row.follow_up_date ? String(row.follow_up_date) : undefined,
      uniqueId: row.unique_id ? String(row.unique_id) : `${row.business_name}-${row.email}`,
      rowNumber: Number(row.id),
    }));
  }

  /** `emailSent` may arrive as the sheet's "Yes"/"No" or as 1/0. */
  upsertLead(lead: SheetLead & { emailSent: 0 | 1 | "Yes" | "No" }): void {
    const sent = String(lead.emailSent) === "1" || String(lead.emailSent) === "Yes";
    this.db
      .prepare(
        `INSERT INTO leads
           (business_name, email, city, business_type, rating, source_url, email_sent,
            date_contacted, reply_status, regional_language, follow_up_date, unique_id, created_at)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
         ON CONFLICT(unique_id) DO UPDATE SET
           business_name = excluded.business_name,
           email = excluded.email,
           city = excluded.city,
           business_type = excluded.business_type,
           rating = excluded.rating,
           source_url = excluded.source_url,
           email_sent = excluded.email_sent,
           date_contacted = excluded.date_contacted,
           reply_status = excluded.reply_status,
           regional_language = excluded.regional_language,
           follow_up_date = excluded.follow_up_date`
      )
      .run(
        lead.businessName,
        lead.email ? normalizeEmail(lead.email) : null,
        lead.city,
        lead.businessType ?? null,
        lead.rating ?? null,
        lead.sourceUrl ?? null,
        sent ? "Yes" : "No",
        lead.dateContacted ?? null,
        lead.replyStatus,
        lead.regionalLanguage ?? null,
        lead.followUpDate ?? null,
        lead.uniqueId,
        new Date().toISOString()
      );
  }

  markReply(email: string, status: SheetLead["replyStatus"], followUpDate?: string): void {
    this.db
      .prepare("UPDATE leads SET reply_status = ?, follow_up_date = ? WHERE email = ?")
      .run(status, followUpDate ?? null, normalizeEmail(email));
  }

  listRepliedLeads(): { email: string; business: string; status: string }[] {
    const rows = this.db
      .prepare("SELECT email, business_name, reply_status FROM leads WHERE reply_status <> 'none'")
      .all() as Row[];
    return rows.map((row) => ({
      email: String(row.email),
      business: String(row.business_name),
      status: String(row.reply_status),
    }));
  }

  recordDailyRun(run: {
    runDate: string;
    leadsTarget: number;
    leadsEmailed: number;
    citiesCovered: string;
    notes?: string;
  }): void {
    this.db
      .prepare(
        "INSERT INTO daily_runs (run_date, leads_target, leads_emailed, cities_covered, notes, created_at) VALUES (?, ?, ?, ?, ?, ?)"
      )
      .run(
        run.runDate,
        run.leadsTarget,
        run.leadsEmailed,
        run.citiesCovered,
        run.notes ?? "",
        new Date().toISOString()
      );
  }

  listDailyRuns(limit = 30): Array<Record<string, unknown>> {
    return this.db.prepare("SELECT * FROM daily_runs ORDER BY id DESC LIMIT ?").all(limit) as Row[];
  }

  /** Dashboard counters; not part of the StateStore contract. */  async stats(): Promise<{
    suppressions: number;
    deliveries: number;
    sendsToday: number;
    runs: number;
    lastRun?: RunObservation;
  }> {
    const one = (sql: string, ...params: Array<string | number>) =>
      Number((this.db.prepare(sql).get(...params) as Row | undefined)?.n ?? 0);
    const today = new Date().toISOString().split("T")[0];
    return {
      suppressions: one("SELECT COUNT(*) AS n FROM suppressions"),
      deliveries: one("SELECT COUNT(*) AS n FROM deliveries"),
      sendsToday: one("SELECT sent AS n FROM daily_sends WHERE run_date = ?", today),
      runs: one("SELECT COUNT(*) AS n FROM run_log"),
      lastRun: (await this.listRunObservations(1))[0],
    };
  }
}

export async function openSqliteStore(path: string): Promise<SqliteStore> {
  return new SqliteStore(path);
}
