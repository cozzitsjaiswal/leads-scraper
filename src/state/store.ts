/**
 * Durable pipeline state.
 *
 * Suppressions, the delivery ledger, daily send counters, runtime toggles and
 * run logs live in D1 so they survive isolate restarts and are shared by every
 * Worker instance. The in-memory implementation exists only for tests and local
 * work behind ALLOW_MEMORY_STATE=true; production refuses to run without DB.
 */

import type { RuntimeConfig } from "../config";
import { normalizeEmail } from "../lib/util";

export type SuppressionReason = "opt_out" | "bounce" | "manual";

export type SuppressionEntry = {
  email: string;
  reason: SuppressionReason;
  createdAt: string;
};

export type RunObservation = {
  at: string;
  runDate: string;
  dryRun: boolean;
  target: number;
  totalFound: number;
  forToday: number;
  cities: string[];
  generated: number;
  sent: number;
  failed: number;
  written: number;
  updated: number;
  skipped: number;
  durationMs: number;
};

export interface StateStore {
  addSuppression(email: string, reason: SuppressionReason): Promise<void>;
  isSuppressed(email: string): Promise<boolean>;
  listSuppressions(limit?: number): Promise<SuppressionEntry[]>;
  hasDelivery(email: string): Promise<boolean>;
  recordDelivery(email: string, runDate: string, gmailMessageId: string): Promise<void>;
  /** Take one slot from the shared daily budget; false once the cap is reached. */
  reserveDailySend(runDate: string, cap: number): Promise<boolean>;
  /** Give a reserved slot back, e.g. when the send failed. */
  releaseDailySend(runDate: string): Promise<void>;
  appendRunObservation(observation: RunObservation): Promise<void>;
  listRunObservations(limit?: number): Promise<RunObservation[]>;
  getRuntimeConfig(): Promise<Partial<RuntimeConfig>>;
  setRuntimeConfig(patch: Partial<RuntimeConfig>): Promise<Partial<RuntimeConfig>>;
  /** Test-only: absent on the durable store. */
  reset?(): Promise<void>;
}

/** D1 binding surface used here, structurally typed to avoid a Workers types dependency. */
export type D1Value = string | number | null;

export interface D1Statement {
  bind(...values: D1Value[]): D1Statement;
  first<T = Record<string, unknown>>(): Promise<T | null>;
  all<T = Record<string, unknown>>(): Promise<{ results?: T[] }>;
  run(): Promise<unknown>;
}

export interface D1Database {
  prepare(sql: string): D1Statement;
  batch(statements: D1Statement[]): Promise<unknown[]>;
}

export class StateStoreUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "StateStoreUnavailableError";
  }
}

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
];

const RUNTIME_CONFIG_KEY = "pipeline";
const RUN_LOG_LIMIT = 100;

/** Rows a D1 write touched (`meta.changes` on Workers, `changes` on shims). */
function changedRows(result: unknown): number {
  const meta = (result as { meta?: { changes?: number } } | null)?.meta;
  const direct = (result as { changes?: number } | null)?.changes;
  const changes = typeof meta?.changes === "number" ? meta.changes : direct;
  return typeof changes === "number" ? changes : 0;
}

class D1Store implements StateStore {
  constructor(private readonly db: D1Database) {}

  /** Idempotent, so the schema can be created by the first request after a deploy. */
  private async ready(): Promise<void> {
    if (readyDatabases.has(this.db)) return;
    await this.db.batch(SCHEMA.map((statement) => this.db.prepare(statement)));
    readyDatabases.add(this.db);
  }

  async addSuppression(email: string, reason: SuppressionReason): Promise<void> {
    await this.ready();
    await this.db
      .prepare(
        "INSERT INTO suppressions (email, reason, created_at) VALUES (?, ?, ?) ON CONFLICT(email) DO NOTHING"
      )
      .bind(normalizeEmail(email), reason, new Date().toISOString())
      .run();
  }

  async isSuppressed(email: string): Promise<boolean> {
    await this.ready();
    const row = await this.db
      .prepare("SELECT 1 AS hit FROM suppressions WHERE email = ? LIMIT 1")
      .bind(normalizeEmail(email))
      .first<{ hit: number }>();
    return row !== null;
  }

  async listSuppressions(limit = 200): Promise<SuppressionEntry[]> {
    await this.ready();
    const { results = [] } = await this.db
      .prepare("SELECT email, reason, created_at FROM suppressions ORDER BY created_at DESC LIMIT ?")
      .bind(limit)
      .all<{ email: string; reason: SuppressionReason; created_at: string }>();
    return results.map((row) => ({
      email: row.email,
      reason: row.reason,
      createdAt: row.created_at,
    }));
  }

  async hasDelivery(email: string): Promise<boolean> {
    await this.ready();
    const row = await this.db
      .prepare("SELECT 1 AS hit FROM deliveries WHERE email = ? LIMIT 1")
      .bind(normalizeEmail(email))
      .first<{ hit: number }>();
    return row !== null;
  }

  async recordDelivery(email: string, runDate: string, gmailMessageId: string): Promise<void> {
    await this.ready();
    await this.db
      .prepare(
        "INSERT INTO deliveries (email, run_date, gmail_message_id, created_at) VALUES (?, ?, ?, ?) ON CONFLICT(email) DO NOTHING"
      )
      .bind(normalizeEmail(email), runDate, gmailMessageId, new Date().toISOString())
      .run();
  }

  async reserveDailySend(runDate: string, cap: number): Promise<boolean> {
    await this.ready();
    // Conditional upsert: the row only moves while sent < cap, so two isolates
    // racing for the last slot cannot both get it.
    const result = await this.db
      .prepare(
        `INSERT INTO daily_sends (run_date, sent) VALUES (?, 1)
         ON CONFLICT(run_date) DO UPDATE SET sent = sent + 1 WHERE sent < ?`
      )
      .bind(runDate, cap)
      .run();
    return changedRows(result) > 0;
  }

  async releaseDailySend(runDate: string): Promise<void> {
    await this.ready();
    await this.db
      .prepare("UPDATE daily_sends SET sent = sent - 1 WHERE run_date = ? AND sent > 0")
      .bind(runDate)
      .run();
  }

  async appendRunObservation(observation: RunObservation): Promise<void> {
    await this.ready();
    await this.db.batch([
      this.db
        .prepare("INSERT INTO run_log (at, run_date, payload) VALUES (?, ?, ?)")
        .bind(observation.at, observation.runDate, JSON.stringify(observation)),
      this.db.prepare(
        `DELETE FROM run_log WHERE id NOT IN (SELECT id FROM run_log ORDER BY id DESC LIMIT ${RUN_LOG_LIMIT})`
      ),
    ]);
  }

  async listRunObservations(limit = 50): Promise<RunObservation[]> {
    await this.ready();
    const { results = [] } = await this.db
      .prepare("SELECT payload FROM run_log ORDER BY id DESC LIMIT ?")
      .bind(limit)
      .all<{ payload: string }>();
    return results.flatMap((row) => {
      try {
        return [JSON.parse(row.payload) as RunObservation];
      } catch {
        return [];
      }
    });
  }

  async getRuntimeConfig(): Promise<Partial<RuntimeConfig>> {
    await this.ready();
    const row = await this.db
      .prepare("SELECT value FROM runtime_config WHERE key = ?")
      .bind(RUNTIME_CONFIG_KEY)
      .first<{ value: string }>();
    if (!row) return {};
    try {
      return JSON.parse(row.value) as Partial<RuntimeConfig>;
    } catch {
      return {};
    }
  }

  async setRuntimeConfig(patch: Partial<RuntimeConfig>): Promise<Partial<RuntimeConfig>> {
    await this.ready();
    const next = { ...(await this.getRuntimeConfig()), ...patch };
    await this.db
      .prepare(
        "INSERT INTO runtime_config (key, value, updated_at) VALUES (?, ?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at"
      )
      .bind(RUNTIME_CONFIG_KEY, JSON.stringify(next), new Date().toISOString())
      .run();
    return next;
  }
}

const readyDatabases = new WeakSet<D1Database>();

export class MemoryStore implements StateStore {
  private suppressions = new Map<string, SuppressionEntry>();
  private deliveries = new Set<string>();
  private dailySends = new Map<string, number>();
  private runLog: RunObservation[] = [];
  private runtimeConfig: Partial<RuntimeConfig> = {};

  async addSuppression(email: string, reason: SuppressionReason): Promise<void> {
    const key = normalizeEmail(email);
    if (!this.suppressions.has(key)) {
      this.suppressions.set(key, { email: key, reason, createdAt: new Date().toISOString() });
    }
  }

  async isSuppressed(email: string): Promise<boolean> {
    return this.suppressions.has(normalizeEmail(email));
  }

  async listSuppressions(limit = 200): Promise<SuppressionEntry[]> {
    return [...this.suppressions.values()].slice(-limit).reverse();
  }

  async hasDelivery(email: string): Promise<boolean> {
    return this.deliveries.has(normalizeEmail(email));
  }

  async recordDelivery(email: string): Promise<void> {
    this.deliveries.add(normalizeEmail(email));
  }

  async reserveDailySend(runDate: string, cap: number): Promise<boolean> {
    const current = this.dailySends.get(runDate) ?? 0;
    if (current >= cap) return false;
    this.dailySends.set(runDate, current + 1);
    return true;
  }

  async releaseDailySend(runDate: string): Promise<void> {
    const current = this.dailySends.get(runDate) ?? 0;
    if (current > 0) this.dailySends.set(runDate, current - 1);
  }

  async appendRunObservation(observation: RunObservation): Promise<void> {
    this.runLog.push(observation);
    if (this.runLog.length > RUN_LOG_LIMIT) this.runLog.shift();
  }

  async listRunObservations(limit = 50): Promise<RunObservation[]> {
    return [...this.runLog].reverse().slice(0, limit);
  }

  async getRuntimeConfig(): Promise<Partial<RuntimeConfig>> {
    return { ...this.runtimeConfig };
  }

  async setRuntimeConfig(patch: Partial<RuntimeConfig>): Promise<Partial<RuntimeConfig>> {
    this.runtimeConfig = { ...this.runtimeConfig, ...patch };
    return { ...this.runtimeConfig };
  }

  async reset(): Promise<void> {
    this.suppressions.clear();
    this.deliveries.clear();
    this.dailySends.clear();
    this.runLog = [];
    this.runtimeConfig = {};
  }
}

let memoryStore: MemoryStore | undefined;

export type StoreEnv = { DB?: D1Database; ALLOW_MEMORY_STATE?: string };

/** The process-wide in-memory store, used by tests and the reset endpoint. */
export function memoryStateStore(): MemoryStore {
  memoryStore ??= new MemoryStore();
  return memoryStore;
}

export function stateStore(env: StoreEnv): StateStore {
  if (env.DB) return new D1Store(env.DB);
  if (env.ALLOW_MEMORY_STATE === "true") return memoryStateStore();
  throw new StateStoreUnavailableError(
    "Durable state requires a D1 binding named DB; set ALLOW_MEMORY_STATE=true only for local tests."
  );
}

export { D1Store };
