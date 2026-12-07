/**
 * Self-hosted server: dashboard, JSON API, opt-out, and the daily scheduler.
 *
 * Auth: when ADMIN_TOKEN is set, the API and dashboard require
 * `Authorization: Bearer <token>` (the dashboard asks once and stores it in
 * the browser). The opt-out link stays public so recipients can always leave.
 */

import { Hono } from "hono";
import { serve } from "@hono/node-server";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { readSelfHostedConfig, readiness, type SelfHostedConfig } from "./config.ts";
import { openSqliteStore, type SqliteStore } from "./sqlite-store.ts";
import { executeRun } from "./run.ts";
import { normalizeEmail } from "../src/lib/util.ts";

const here = dirname(fileURLToPath(import.meta.url));
const dashboardHtml = () => readFileSync(join(here, "dashboard.html"), "utf8");

/** Minimal .env reader so the app runs without any dependency or wrapper. */
export function loadEnvFile(path = ".env"): void {
  try {
    for (const line of readFileSync(path, "utf8").split("\n")) {
      const match = line.match(/^\s*([A-Z0-9_]+)\s*=\s*(.*)\s*$/);
      if (!match) continue;
      const [, key, raw] = match;
      if (process.env[key] !== undefined) continue;
      process.env[key] = raw.replace(/^["']|["']$/g, "");
    }
  } catch {
    // No .env file: environment variables alone are fine.
  }
}

function authorized(request: Request, config: SelfHostedConfig): boolean {
  if (!config.adminToken) return true;
  const header = request.headers.get("Authorization") ?? "";
  return header.replace(/^Bearer\s+/i, "").trim() === config.adminToken;
}

export function createApp(store: SqliteStore, config: SelfHostedConfig): Hono {
  const app = new Hono();

  const guard = (request: Request): Response | null =>
    authorized(request, config)
      ? null
      : new Response(JSON.stringify({ error: "Unauthorized: send Authorization: Bearer <ADMIN_TOKEN>" }), {
          status: 401,
          headers: { "Content-Type": "application/json", "WWW-Authenticate": "Bearer" },
        });

  app.get("/", (c) => c.html(dashboardHtml()));

  app.get("/api/health", (c) =>
    c.json({
      status: "ok",
      timestamp: new Date().toISOString(),
      selfHosted: true,
      freeStack: { discovery: "openstreetmap", mail: "smtp", state: "sqlite" },
      readiness: readiness(config),
      stats: store.stats(),
    })
  );

  app.get("/api/config", (c) => {
    const denied = guard(c.req.raw);
    if (denied) return denied;
    const { smtpPass, adminToken, ...safe } = config;
    return c.json({
      config: { ...safe, smtpPassConfigured: Boolean(smtpPass), adminTokenConfigured: Boolean(adminToken) },
      runtime: store.getRuntimeConfig(),
      readiness: readiness(config),
    });
  });

  app.post("/api/config", async (c) => {
    const denied = guard(c.req.raw);
    if (denied) return denied;
    const body = (await c.req.json()) as Record<string, unknown>;
    const allowed: Record<string, "boolean" | "count"> = {
      dryRun: "boolean",
      killSwitch: "boolean",
      enableScheduler: "boolean",
      enableQualityChecks: "boolean",
      enableScoring: "boolean",
      maxSendsPerRun: "count",
      maxSendsPerDay: "count",
    };
    const patch: Record<string, boolean | number> = {};
    const rejected: string[] = [];
    for (const [key, kind] of Object.entries(allowed)) {
      if (!(key in body)) continue;
      const value = body[key];
      if (kind === "boolean" && typeof value === "boolean") patch[key] = value;
      else if (kind === "count" && typeof value === "number" && value >= 1) patch[key] = Math.floor(value);
      else rejected.push(key);
    }
    for (const key of Object.keys(body)) if (!(key in allowed)) rejected.push(key);
    return c.json({ ok: true, runtime: await store.setRuntimeConfig(patch), rejected });
  });

  app.post("/api/pipeline/run", async (c) => {
    const denied = guard(c.req.raw);
    if (denied) return denied;
    // Runtime toggles saved from the dashboard override the .env defaults.
    const runtime = await store.getRuntimeConfig();
    const effective = { ...config, ...runtime } as SelfHostedConfig;
    const body = c.req.query("dryRun") === "true" ? { dryRun: true } : {};
    const outcome = await executeRun(store, effective, body);
    return c.json(outcome.body, outcome.status as 200);
  });

  app.get("/api/leads", (c) => {
    const denied = guard(c.req.raw);
    if (denied) return denied;
    return c.json({ leads: store.listLeads(Number(c.req.query("limit") ?? 200)) });
  });

  app.get("/api/runs", (c) => {
    const denied = guard(c.req.raw);
    if (denied) return denied;
    return c.json({ runs: store.listRunObservations(50), dailyRuns: store.listDailyRuns(30) });
  });

  app.get("/api/suppressions", (c) => {
    const denied = guard(c.req.raw);
    if (denied) return denied;
    return c.json({ suppressions: store.listSuppressions(200) });
  });

  // Public: recipients must be able to leave without a token.
  app.get("/api/opt-out", async (c) => {
    const email = c.req.query("email") ?? "";
    if (!email.includes("@")) return c.json({ error: "valid email required" }, 400);
    await store.addSuppression(email, "manual");
    return c.html(
      `<!doctype html><meta charset="utf-8"><title>Opted out</title>
       <p style="font:16px system-ui;padding:2rem">${normalizeEmail(email)} will not receive further outreach.</p>`
    );
  });

  app.post("/api/suppress", async (c) => {
    const denied = guard(c.req.raw);
    if (denied) return denied;
    const body = (await c.req.json()) as { email?: string; reason?: string };
    if (!body.email?.includes("@")) return c.json({ error: "valid email required" }, 400);
    await store.addSuppression(body.email, body.reason === "bounce" ? "bounce" : "manual");
    return c.json({ ok: true, email: normalizeEmail(body.email) });
  });

  return app;
}

/** Run the pipeline once a day at SCHEDULE_HOUR:SCHEDULE_MINUTE in the configured zone. */
export function startScheduler(store: SqliteStore, config: SelfHostedConfig): () => void {
  let timer: NodeJS.Timeout | undefined;
  let running = false;

  const nextRunAt = (): Date => {
    const now = new Date();
    const next = new Date(now);
    next.setHours(config.scheduleHour, config.scheduleMinute, 0, 0);
    if (next.getTime() <= now.getTime()) next.setDate(next.getDate() + 1);
    return next;
  };

  const tick = async () => {
    if (running) return;
    running = true;
    try {
      const runtime = await store.getRuntimeConfig();
      const effective = { ...config, ...runtime } as SelfHostedConfig;
      if (!effective.enableScheduler) return;
      const outcome = await executeRun(store, effective);
      console.log(`[Scheduler] run finished (${outcome.status})`, JSON.stringify(outcome.body.emails ?? {}));
    } catch (error) {
      console.error("[Scheduler] run failed:", error instanceof Error ? error.message : error);
    } finally {
      running = false;
      schedule();
    }
  };

  const schedule = () => {
    const at = nextRunAt();
    const delay = Math.max(1000, at.getTime() - Date.now());
    console.log(`[Scheduler] next run at ${at.toLocaleString("en-IN", { timeZone: config.timezone })}`);
    timer = setTimeout(tick, delay);
    timer.unref?.();
  };

  schedule();
  return () => timer && clearTimeout(timer);
}

export async function start(): Promise<void> {
  loadEnvFile();
  const config = readSelfHostedConfig(process.env);
  const store = await openSqliteStore(config.databasePath);
  const app = createApp(store, config);

  serve({ fetch: app.fetch, port: config.port, hostname: config.host }, (info) => {
    const state = readiness(config);
    console.log(`Lead-gen self-hosted on http://${config.host}:${info.port}`);
    console.log(`  database: ${config.databasePath}`);
    console.log(`  sending:  ${state.sending ? "live" : "not ready (dry run or SMTP missing)"}`);
    console.log(`  scheduler: ${state.scheduler ? "on" : "off"}`);
    for (const problem of state.problems) console.log(`  ! ${problem}`);
  });

  const stopScheduler = startScheduler(store, config);
  const shutdown = () => {
    stopScheduler();
    store.close();
    process.exit(0);
  };
  process.on("SIGINT", shutdown);
  process.on("SIGTERM", shutdown);
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  start().catch((error) => {
    console.error(error);
    process.exit(1);
  });
}
