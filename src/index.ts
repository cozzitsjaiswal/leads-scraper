/**
 * Lead Generation Pipeline - Cloudflare Workers
 *
 * HTTP API plus the daily Cron Trigger entry point. Both paths run the same
 * pipeline; all shared state lives in D1 through src/state/store.ts.
 */

import { Hono } from "hono";
import {
  createSheetsClient,
  runSheetsPipeline,
  SheetsApiError,
  SheetLead,
  PipelineEmailContent,
} from "./integrations/google-sheets";
import {
  assignRegionalLanguage,
  contactDetailsFromEnv,
  discoverLeadsForToday,
} from "./discovery/business-discovery";
import { generateBilingualEmail } from "./templates/bilingual-email";
import { readConfig, RuntimeConfig } from "./config";
import { getGmailAccessToken } from "./auth/gmail-oauth";
import { prepareLeads } from "./discovery/lead-quality";
import {
  memoryStateStore,
  stateStore,
  StateStoreUnavailableError,
  type D1Database,
  type StateStore,
} from "./state/store";
import { normalizeEmail, privateJson, requireSameOrigin, today } from "./lib/util";

type Env = {
  DB?: D1Database;
  GOOGLE_SHEET_ID?: string;
  APIFY_TOKEN?: string;
  /** "false" disables the paid Apify website contact lookup. */
  APIFY_CONTACT_DETAILS?: string;
  DRY_RUN?: string;
  KILL_SWITCH?: string;
  ENABLE_SCHEDULER?: string;
  ENABLE_LEAD_SCORING?: string;
  ENABLE_QUALITY_CHECKS?: string;
  ENABLE_REPLY_TRACKING?: string;
  GMAIL_REFRESH_TOKEN?: string;
  GOOGLE_CLIENT_ID?: string;
  GOOGLE_CLIENT_SECRET?: string;
  OPT_OUT_BASE_URL?: string;
  MAX_SENDS_PER_RUN?: string;
  MAX_SENDS_PER_DAY?: string;
  APIFY_MAX_PLACES_PER_QUERY?: string;
  APIFY_MAX_QUERIES_PER_CITY?: string;
  APIFY_MAX_CITIES?: string;
  ENABLED_CITIES?: string;
  ENABLED_BUSINESS_TYPES?: string;
  ENABLE_TEST_ENDPOINTS?: string;
  /** Local/test only: allow the in-memory store when no D1 binding exists. */
  ALLOW_MEMORY_STATE?: string;
};

type ScheduledEvent = {
  cron: string;
  scheduledTime: number;
};

const app = new Hono<{ Bindings: Env }>();

// Volume ramp-up: min(40, prev × 5 + 5)
function calculateTarget(previousCount: number): number {
  return Math.min(40, previousCount * 5 + 5);
}

function dayNumber(previousCount: number): number {
  return previousCount === 0 ? 1 : Math.ceil(previousCount / 5) + 1;
}

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** Bearer token from the caller, else a refreshed one from the stored credentials. */
async function accessToken(env: Env, authorization?: string): Promise<string> {
  const fromHeader = (authorization ?? "").replace(/^Bearer\s+/i, "").trim();
  if (fromHeader) return fromHeader;

  const config = readConfig(env);
  const refreshed = await getGmailAccessToken(
    config.gmailRefreshToken,
    config.gmailClientId,
    config.gmailClientSecret
  );
  if (!refreshed) throw new Error("No Gmail access token or refresh token configured");
  return refreshed;
}

async function resolveConfig(env: Env, store: StateStore): Promise<RuntimeConfig> {
  return { ...readConfig(env), ...(await store.getRuntimeConfig()) };
}

/** Config as returned to clients, with credentials reduced to flags. */
function publicConfig(config: RuntimeConfig) {
  const { gmailRefreshToken, gmailClientId, gmailClientSecret, ...rest } = config;
  return {
    ...rest,
    gmailRefreshTokenConfigured: Boolean(gmailRefreshToken),
    gmailClientConfigured: Boolean(gmailClientId && gmailClientSecret),
  };
}

function storeUnavailable(error: unknown): Response {
  return privateJson(
    {
      error: messageOf(error),
      hint: "Create a D1 database and bind it as DB in wrangler.jsonc; the pipeline cannot keep suppressions, sends or toggles without it.",
    },
    500
  );
}

/** The store, or the response to send when durable state is not configured. */
function openStore(env: Env): StateStore | Response {
  try {
    return stateStore(env);
  } catch (error) {
    return storeUnavailable(error);
  }
}

/** Map a failure to an HTTP status plus a hint the caller can act on. */
function describeError(error: unknown): { status: 401 | 404 | 500; error: string; hint?: string } {
  const message = messageOf(error);

  if (error instanceof StateStoreUnavailableError) {
    return {
      status: 500,
      error: message,
      hint: "Create a D1 database and bind it as DB in wrangler.jsonc.",
    };
  }

  if (error instanceof SheetsApiError) {
    if (error.status === 401 || error.status === 403) {
      return {
        status: 401,
        error: message,
        hint: "The access token is missing, expired, or lacks the Sheets and Gmail scopes.",
      };
    }
    if (error.status === 400 || error.status === 404) {
      return {
        status: 404,
        error: message,
        hint: "GOOGLE_SHEET_ID must be the ID from the sheet URL (/spreadsheets/d/<ID>/edit) and the sheet must be shared with the signed-in account.",
      };
    }
  }

  return { status: 500, error: message };
}

type RunOutcome = { status: number; body: unknown };

/**
 * One discovery -> email -> record pass. Returns a status/body pair instead of
 * a Response so the Cron handler can log it without a synthetic request.
 */
async function executeDailyRun(
  env: Env,
  store: StateStore,
  config: RuntimeConfig,
  token: string
): Promise<RunOutcome> {
  const sheetId = env.GOOGLE_SHEET_ID || "";
  if (!sheetId) return { status: 500, body: { error: "GOOGLE_SHEET_ID not configured" } };
  if (config.killSwitch) {
    return { status: 503, body: { error: "Pipeline kill switch is active" } };
  }

  const started = Date.now();
  const sheetsClient = createSheetsClient(sheetId, token);

  const previousLeads = await sheetsClient.readPreviousLeads();
  const previousCount = previousLeads.length;
  const target = Math.min(calculateTarget(previousCount), config.maxSendsPerRun);

  const { candidates, citiesSearched, totalFound } = await discoverLeadsForToday(
    target,
    env.APIFY_TOKEN,
    contactDetailsFromEnv(env.APIFY_CONTACT_DETAILS),
    {
      cities: config.enabledCities,
      businessTypes: config.enabledTypes.length
        ? config.enabledTypes.slice(0, config.maxApifyQueriesPerCity)
        : undefined,
      maxCities: config.maxDiscoveryCities,
      maxPlacesPerQuery: config.maxApifyPlacesPerQuery,
    }
  );

  const prepared = prepareLeads(candidates, {
    quality: config.enableQualityChecks,
    scoring: config.enableScoring,
  });

  const dateContacted = today();
  const emails = new Map<string, PipelineEmailContent>();
  const targetLeads: SheetLead[] = [];
  for (const candidate of prepared) {
    const email = normalizeEmail(candidate.email);
    if (await store.isSuppressed(email)) continue;
    const regionalLanguage = assignRegionalLanguage(candidate.city);
    emails.set(
      email,
      generateBilingualEmail(candidate.businessName, regionalLanguage, email, config.optOutBaseUrl)
    );
    targetLeads.push({
      businessName: candidate.businessName,
      email,
      city: candidate.city,
      businessType: candidate.businessType,
      rating: candidate.rating,
      sourceUrl: candidate.sourceUrl,
      emailSent: 0,
      dateContacted,
      regionalLanguage,
      replyStatus: "none",
      uniqueId: `${candidate.businessName.toLowerCase()}-${email}`,
    });
  }

  const result = await runSheetsPipeline(sheetsClient, targetLeads, emails, {
    store,
    dryRun: config.dryRun,
    maxSendsPerRun: config.maxSendsPerRun,
    maxSendsPerDay: config.maxSendsPerDay,
  });
  const dailyRuns = await sheetsClient.readDailyRuns();

  await store.appendRunObservation({
    at: new Date().toISOString(),
    runDate: dateContacted,
    dryRun: config.dryRun,
    target,
    totalFound,
    forToday: targetLeads.length,
    cities: citiesSearched,
    generated: emails.size,
    sent: result.newLeadsEmailed,
    failed: result.failedEmails.length,
    written: result.written,
    updated: result.updated,
    skipped: result.skipped.length,
    durationMs: Date.now() - started,
  });
  console.log("[Run] " + JSON.stringify({ runDate: dateContacted, target, sent: result.newLeadsEmailed }));

  return {
    status: 200,
    body: {
      success: true,
      target,
      day: dayNumber(previousCount),
      discovery: {
        totalFound,
        forToday: targetLeads.length,
        citiesSearched,
        apifyConfigured: Boolean(env.APIFY_TOKEN),
        budget: {
          placesPerQuery: config.maxApifyPlacesPerQuery,
          maxCities: config.maxDiscoveryCities,
        },
      },
      emails: {
        generated: emails.size,
        sent: result.newLeadsEmailed,
        failed: result.failedEmails.length,
      },
      config: { dryRun: config.dryRun, killSwitch: config.killSwitch },
      ...result,
      dailyRunsCount: dailyRuns.length,
      sheetId,
    },
  };
}

app.get("/api/pipeline/target", (c) => {
  const previousCount = parseInt(c.req.query("previousCount") || "0");
  const target = calculateTarget(previousCount);
  return c.json({ target, formula: "min(40, prev × 5 + 5)", day: dayNumber(previousCount), previousCount });
});

app.post("/api/pipeline/run", async (c) => {
  const denied = requireSameOrigin(c.req.raw);
  if (denied) return denied;

  const env = c.env ?? {};
  const store = openStore(env);
  if (store instanceof Response) return store;

  try {
    const token = await accessToken(env, c.req.header("Authorization"));
    const outcome = await executeDailyRun(env, store, await resolveConfig(env, store), token);
    return privateJson(outcome.body, outcome.status);
  } catch (error) {
    const failure = describeError(error);
    console.error("Pipeline run failed:", failure.error);
    return privateJson({ error: failure.error, hint: failure.hint }, failure.status);
  }
});

app.get("/api/pipeline/status", async (c) => {
  const sheetId = c.env?.GOOGLE_SHEET_ID || "";
  const token = (c.req.header("Authorization") ?? "").replace(/^Bearer\s+/i, "").trim();

  if (!sheetId || !token) {
    return c.json({ error: "Missing sheet ID or auth token" }, 400);
  }

  try {
    const sheetsClient = createSheetsClient(sheetId, token);
    const previousLeads = await sheetsClient.readPreviousLeads();
    const dailyRuns = await sheetsClient.readDailyRuns();
    const replies = await sheetsClient.checkForReplies();
    const info = await sheetsClient.getSpreadsheetInfo();

    return c.json({
      sheetTitle: info.title,
      sheetId,
      previousLeads: previousLeads.length,
      emailedLeads: previousLeads.filter((lead) => lead.emailSent === 1).length,
      dailyRuns: dailyRuns.length,
      recentReplies: replies.length,
      rampUp: { formula: "min(40, prev × 5 + 5)", example: "Day 1: 5, Day 2: 10, Day 7: 40 (capped)" },
    });
  } catch (error) {
    const failure = describeError(error);
    return c.json({ error: failure.error, hint: failure.hint }, failure.status);
  }
});

/** Test-only: clears the in-memory store. Never available with a D1 binding. */
app.post("/api/test/reset", async (c) => {
  if (c.env?.ENABLE_TEST_ENDPOINTS !== "true") return c.notFound();
  await memoryStateStore().reset();
  return c.json({ ok: true });
});

app.get("/health", (c) =>
  c.json({
    status: "ok",
    timestamp: new Date().toISOString(),
    sheetId: c.env?.GOOGLE_SHEET_ID || "not-set",
    apifyConfigured: Boolean(c.env?.APIFY_TOKEN),
    state: c.env?.DB ? "d1" : "memory",
  })
);

app.get("/api/ops/config", async (c) => {
  const denied = requireSameOrigin(c.req.raw);
  if (denied) return denied;
  const env = c.env ?? {};
  const store = openStore(env);
  if (store instanceof Response) return store;
  return privateJson({
    env: publicConfig(readConfig(env)),
    runtime: await store.getRuntimeConfig(),
  });
});

/** Runtime toggles an operator may change, with the type each value must have. */
const RUNTIME_KEYS: Record<string, "boolean" | "count" | "list" | "url"> = {
  dryRun: "boolean",
  killSwitch: "boolean",
  enableScheduler: "boolean",
  enableScoring: "boolean",
  enableQualityChecks: "boolean",
  enableReplyTracking: "boolean",
  maxSendsPerRun: "count",
  maxSendsPerDay: "count",
  maxApifyPlacesPerQuery: "count",
  maxApifyQueriesPerCity: "count",
  maxDiscoveryCities: "count",
  enabledCities: "list",
  enabledTypes: "list",
  optOutBaseUrl: "url",
};

/** Keep only well-typed runtime toggles; report everything else as rejected. */
function sanitizeRuntimePatch(body: Record<string, unknown>): {
  patch: Partial<RuntimeConfig>;
  rejected: string[];
} {
  const patch: Record<string, unknown> = {};
  const rejected: string[] = [];
  for (const [key, kind] of Object.entries(RUNTIME_KEYS)) {
    if (!(key in body)) continue;
    const value = body[key];
    if (kind === "boolean" && typeof value === "boolean") patch[key] = value;
    else if (kind === "count" && typeof value === "number" && Number.isFinite(value) && value >= 1) {
      patch[key] = Math.floor(value);
    } else if (kind === "list" && Array.isArray(value) && value.every((item) => typeof item === "string")) {
      patch[key] = value.map((item) => item.trim().toLowerCase()).filter(Boolean);
    } else if (kind === "url" && typeof value === "string" && /^https?:\/\/[^\s]+$/.test(value)) {
      patch[key] = value.trim().replace(/\/$/, "");
    } else {
      rejected.push(key);
    }
  }
  for (const key of Object.keys(body)) {
    if (!(key in RUNTIME_KEYS)) rejected.push(key);
  }
  return { patch: patch as Partial<RuntimeConfig>, rejected };
}

app.post("/api/ops/config", async (c) => {
  const denied = requireSameOrigin(c.req.raw);
  if (denied) return denied;
  const env = c.env ?? {};
  const store = openStore(env);
  if (store instanceof Response) return store;

  const body = (await c.req.json()) as Record<string, unknown>;
  const { patch, rejected } = sanitizeRuntimePatch(body);
  const runtime = await store.setRuntimeConfig(patch);
  return privateJson({ ok: true, runtime, rejected });
});

app.get("/api/ops/observability", async (c) => {
  const denied = requireSameOrigin(c.req.raw);
  if (denied) return denied;
  const store = openStore(c.env ?? {});
  if (store instanceof Response) return store;
  return privateJson({
    runs: await store.listRunObservations(50),
    suppressions: await store.listSuppressions(200),
  });
});

app.get("/api/opt-out", async (c) => {
  const email = c.req.query("email") ?? "";
  if (!email.includes("@")) return privateJson({ error: "valid email required" }, 400);

  const store = openStore(c.env ?? {});
  if (store instanceof Response) return store;

  await store.addSuppression(email, "manual");
  return privateJson({
    ok: true,
    email: normalizeEmail(email),
    message: "You will not receive further outreach.",
  });
});

app.post("/api/replies/sync", async (c) => {
  const denied = requireSameOrigin(c.req.raw);
  if (denied) return denied;

  const env = c.env ?? {};
  const store = openStore(env);
  if (store instanceof Response) return store;

  const config = await resolveConfig(env, store);
  if (!config.enableReplyTracking) return privateJson({ skipped: "reply tracking disabled" });

  try {
    const token = await accessToken(env, c.req.header("Authorization"));
    const client = createSheetsClient(env.GOOGLE_SHEET_ID ?? "", token);
    const messages = await client.listRecentInbox("newer_than:7d -in:sent", 50);
    const classified: Array<{ from: string; subject: string; status: string }> = [];
    for (const message of messages) {
      const from = normalizeEmail(message.from.match(/<([^>]+)>/)?.[1] ?? message.from);
      if (!from.includes("@")) continue;
      const status = await client.recordReply(from, message.subject, message.snippet);
      if (status === "opt_out" || status === "bounce") await store.addSuppression(from, status);
      classified.push({ from, subject: message.subject, status });
    }
    return privateJson({ ok: true, classified });
  } catch (error) {
    return privateJson({ error: messageOf(error) }, 500);
  }
});

/** Cron Trigger entry point: the production scheduler for the daily run. */
async function scheduled(_event: ScheduledEvent, env: Env): Promise<void> {
  const store = openStore(env);
  if (store instanceof Response) {
    console.error("[Cron] durable state unavailable:", await store.text());
    return;
  }

  const config = await resolveConfig(env, store);
  if (!config.enableScheduler) {
    console.log("[Cron] scheduler disabled");
    return;
  }

  try {
    const token = await accessToken(env);
    const outcome = await executeDailyRun(env, store, config, token);
    console.log(`[Cron] run finished (${outcome.status})`, JSON.stringify(outcome.body));
  } catch (error) {
    console.error("[Cron] run failed:", messageOf(error));
  }
}

export default {
  fetch: app.fetch,
  scheduled,
};
