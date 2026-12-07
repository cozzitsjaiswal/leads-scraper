/**
 * Configuration for the self-hosted app, read from the environment (and the
 * optional .env file). Everything here is free: a local SQLite file, an SMTP
 * account you already own, and OpenStreetMap for discovery.
 */

export type SelfHostedConfig = {
  port: number;
  host: string;
  appOrigin: string;
  databasePath: string;
  adminToken: string;

  /** SMTP (Gmail app password, Zoho, your own mail server, ...). */
  smtpHost: string;
  smtpPort: number;
  smtpSecure: boolean;
  smtpUser: string;
  smtpPass: string;
  mailFrom: string;

  /** Optional SMTP HTTP proxy, e.g. a local relay. */
  smtpUrl?: string;

  /** Discovery (OpenStreetMap / Nominatim). */
  nominatimUrl: string;
  userAgent: string;
  contactEmail: string;

  /** Outreach controls. */
  dryRun: boolean;
  killSwitch: boolean;
  enableScheduler: boolean;
  enableQualityChecks: boolean;
  enableScoring: boolean;
  enableReplyTracking: boolean;

  maxSendsPerRun: number;
  maxSendsPerDay: number;
  maxDiscoveryCities: number;
  maxPlacesPerQuery: number;
  minRating: number;
  enabledCities: string[];
  enabledTypes: string[];

  scheduleHour: number;
  scheduleMinute: number;
  timezone: string;
};

function trimmed(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function flag(value: unknown, fallback: boolean): boolean {
  const raw = trimmed(value).toLowerCase();
  if (!raw) return fallback;
  return /^(1|true|yes|on)$/.test(raw);
}

function numberValue(value: unknown, fallback: number, min = 0): number {
  const parsed = Number(trimmed(value));
  return Number.isFinite(parsed) && parsed >= min ? Math.floor(parsed) : fallback;
}

function listValue(value: unknown): string[] {
  return trimmed(value)
    .split(",")
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean);
}

export const DEFAULT_CITIES = [
  "mumbai",
  "pune",
  "nagpur",
  "bengaluru",
  "delhi-ncr",
  "hyderabad",
  "ahmedabad",
  "surat",
  "chennai",
  "jaipur",
  "chandigarh",
];

export const DEFAULT_TYPES = [
  "clinic",
  "hospital",
  "dental",
  "eye-care",
  "car-workshop",
  "detailing",
  "retail",
  "boutique",
];

export function readSelfHostedConfig(env: Record<string, string | undefined>): SelfHostedConfig {
  const port = numberValue(env.PORT, 3000, 1);
  const appOrigin = trimmed(env.APP_ORIGIN) || `http://127.0.0.1:${port}`;

  return {
    port,
    host: trimmed(env.HOST) || "127.0.0.1",
    appOrigin: appOrigin.replace(/\/$/, ""),
    databasePath: trimmed(env.DATABASE_PATH) || "data/leadgen.sqlite",
    adminToken: trimmed(env.ADMIN_TOKEN),

    smtpHost: trimmed(env.SMTP_HOST),
    smtpPort: numberValue(env.SMTP_PORT, 587, 1),
    smtpSecure: flag(env.SMTP_SECURE, false),
    smtpUser: trimmed(env.SMTP_USER),
    smtpPass: trimmed(env.SMTP_PASS),
    mailFrom: trimmed(env.MAIL_FROM) || trimmed(env.SMTP_USER),
    smtpUrl: trimmed(env.SMTP_URL) || undefined,

    nominatimUrl: (trimmed(env.NOMINATIM_URL) || "https://nominatim.openstreetmap.org").replace(/\/$/, ""),
    userAgent: trimmed(env.USER_AGENT) || "leadgen-selfhosted/1.0 (self-hosted lead discovery)",
    contactEmail: trimmed(env.CONTACT_EMAIL) || "leadgen@localhost",

    dryRun: flag(env.DRY_RUN, true),
    killSwitch: flag(env.KILL_SWITCH, false),
    enableScheduler: flag(env.ENABLE_SCHEDULER, false),
    enableQualityChecks: flag(env.ENABLE_QUALITY_CHECKS, true),
    enableScoring: flag(env.ENABLE_LEAD_SCORING, true),
    enableReplyTracking: flag(env.ENABLE_REPLY_TRACKING, true),

    maxSendsPerRun: numberValue(env.MAX_SENDS_PER_RUN, 40, 1),
    maxSendsPerDay: numberValue(env.MAX_SENDS_PER_DAY, 40, 1),
    maxDiscoveryCities: numberValue(env.MAX_DISCOVERY_CITIES, 11, 1),
    maxPlacesPerQuery: numberValue(env.MAX_PLACES_PER_QUERY, 30, 1),
    minRating: Number(trimmed(env.MIN_RATING) || "4.5"),
    enabledCities: listValue(env.ENABLED_CITIES).length ? listValue(env.ENABLED_CITIES) : DEFAULT_CITIES,
    enabledTypes: listValue(env.ENABLED_BUSINESS_TYPES).length
      ? listValue(env.ENABLED_BUSINESS_TYPES)
      : DEFAULT_TYPES,

    scheduleHour: numberValue(env.SCHEDULE_HOUR, 6, 0),
    scheduleMinute: numberValue(env.SCHEDULE_MINUTE, 0, 0),
    timezone: trimmed(env.SCHEDULE_TIMEZONE) || "Asia/Kolkata",
  };
}

/** A quick readiness report shown on the dashboard and /api/health. */
export function readiness(config: SelfHostedConfig): {
  smtp: boolean;
  adminToken: boolean;
  database: string;
  sending: boolean;
  scheduler: boolean;
  problems: string[];
} {
  const problems: string[] = [];
  const smtp = Boolean(config.smtpHost && config.smtpUser && config.smtpPass && config.mailFrom);
  if (!smtp) problems.push("SMTP is not configured; sending is unavailable (discovery and dry runs still work).");
  if (!config.adminToken) problems.push("ADMIN_TOKEN is empty; the dashboard and API are unauthenticated.");
  if (config.dryRun) problems.push("DRY_RUN is on: leads are discovered and emails rendered but nothing is sent.");
  if (config.killSwitch) problems.push("KILL_SWITCH is on: runs stop before any outbound work.");
  return {
    smtp,
    adminToken: Boolean(config.adminToken),
    database: config.databasePath,
    sending: smtp && !config.dryRun && !config.killSwitch,
    scheduler: config.enableScheduler,
    problems,
  };
}
