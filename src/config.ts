export type RuntimeConfig = {
  dryRun: boolean;
  killSwitch: boolean;
  enableScheduler: boolean;
  enableScoring: boolean;
  enableQualityChecks: boolean;
  enableReplyTracking: boolean;
  gmailRefreshToken?: string;
  gmailClientId?: string;
  gmailClientSecret?: string;
  optOutBaseUrl?: string;
  maxSendsPerRun: number;
  maxSendsPerDay: number;
  maxApifyPlacesPerQuery: number;
  maxApifyQueriesPerCity: number;
  maxDiscoveryCities: number;
  enabledCities: string[];
  enabledTypes: string[];
};

function trimmed(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function flag(value: unknown, fallback: boolean): boolean {
  const raw = trimmed(value).toLowerCase();
  if (!raw) return fallback;
  return /^(1|true|yes|on)$/.test(raw);
}

function numberValue(value: unknown, fallback: number, min: number): number {
  const parsed = Number(trimmed(value));
  return Number.isFinite(parsed) && parsed >= min ? Math.floor(parsed) : fallback;
}

function listValue(value: unknown): string[] {
  return trimmed(value)
    .split(",")
    .map((item) => item.trim().toLowerCase())
    .filter(Boolean);
}

export function readConfig(env: Record<string, unknown> = {}): RuntimeConfig {
  return {
    dryRun: flag(env.DRY_RUN, false),
    killSwitch: flag(env.KILL_SWITCH, false),
    enableScheduler: flag(env.ENABLE_SCHEDULER, false),
    enableScoring: flag(env.ENABLE_LEAD_SCORING, true),
    enableQualityChecks: flag(env.ENABLE_QUALITY_CHECKS, true),
    enableReplyTracking: flag(env.ENABLE_REPLY_TRACKING, true),
    gmailRefreshToken: trimmed(env.GMAIL_REFRESH_TOKEN) || undefined,
    gmailClientId: trimmed(env.GOOGLE_CLIENT_ID) || undefined,
    gmailClientSecret: trimmed(env.GOOGLE_CLIENT_SECRET) || undefined,
    optOutBaseUrl: trimmed(env.OPT_OUT_BASE_URL) || undefined,
    maxSendsPerRun: numberValue(env.MAX_SENDS_PER_RUN, 40, 1),
    maxSendsPerDay: numberValue(env.MAX_SENDS_PER_DAY, 40, 1),
    maxApifyPlacesPerQuery: numberValue(env.APIFY_MAX_PLACES_PER_QUERY, 15, 1),
    maxApifyQueriesPerCity: numberValue(env.APIFY_MAX_QUERIES_PER_CITY, 8, 1),
    maxDiscoveryCities: numberValue(env.APIFY_MAX_CITIES, 11, 1),
    enabledCities: listValue(env.ENABLED_CITIES),
    enabledTypes: listValue(env.ENABLED_BUSINESS_TYPES),
  };
}

/**
 * Local-parts that route to a shared mailbox instead of a person. Mail sent to
 * these is read by whoever is on the desk, so they convert worse and draw more
 * complaints than a named owner's address.
 */
export const ROLE_MAILBOXES = [
  "accounts",
  "admin",
  "billing",
  "bookings",
  "careers",
  "contact",
  "enquiries",
  "enquiry",
  "feedback",
  "hello",
  "help",
  "hr",
  "info",
  "mail",
  "manager",
  "marketing",
  "noreply",
  "office",
  "orders",
  "owner",
  "reception",
  "sales",
  "service",
  "shop",
  "support",
  "team",
  "webmaster",
];
