/**
 * Test harness for the lead-generation pipeline.
 *
 * Provides fake Apify / Google Sheets / Gmail backends plus a loader that
 * bundles the real Worker entry point, so tests drive src/index.ts end to end
 * over HTTP without network access or OAuth credentials.
 */

import { build } from "esbuild";
import { mkdtemp } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

export const LEAD_HEADER = [
  "Business Name",
  "Email",
  "City",
  "Business Type",
  "Rating",
  "Source URL",
  "Email Sent",
  "Date Contacted",
  "Reply Status",
  "Regional Language",
  "Follow-Up Date",
];

export const RUN_HEADER = [
  "Run Date",
  "Leads Target",
  "Leads Emailed",
  "Cities Covered",
  "Notes",
];

let workerPromise;

/** Bundle and import the Worker once per test process. */
export function loadWorker() {
  if (!workerPromise) {
    workerPromise = (async () => {
      const dir = await mkdtemp(join(tmpdir(), "leadgen-test-"));
      const outfile = join(dir, "worker.mjs");
      await build({
        entryPoints: [new URL("../src/index.ts", import.meta.url).pathname],
        bundle: true,
        format: "esm",
        platform: "neutral",
        outfile,
        logLevel: "silent",
      });
      return (await import(pathToFileURL(outfile).href)).default;
    })();
  }
  return workerPromise;
}

/** One Leads row: positional, matching columns A-K of the sheet. */
export function leadRow({
  name,
  email,
  city,
  businessType = "clinic",
  rating = 4.8,
  sourceUrl = "https://maps.example/place",
  emailSent = "No",
  dateContacted = "2026-11-20",
  replyStatus = "none",
  regionalLanguage = "Marathi",
}) {
  return [
    name,
    email,
    city,
    businessType,
    rating,
    sourceUrl,
    emailSent,
    dateContacted,
    replyStatus,
    regionalLanguage,
    "",
  ];
}

const slug = (value) => value.replace(/\s+/g, "-");

/**
 * Canned Apify dataset for one "<business type> in <city>" search.
 * Includes rows the pipeline must filter out (own website, rating below 4.5)
 * and reused anchors for the skip/retry/failure/encoding scenarios.
 *
 * The actor only reads business websites for e-mail addresses when the run
 * asks for contact details, so e-mails are stripped unless that flag is set.
 */
function defaultPlaces(businessType, city, contactDetails) {
  const base = slug(`${businessType}-${city}`);
  const places = [
    {
      title: `${businessType} ${city} one`,
      email: `${slug(businessType)}-${slug(city)}@example.com`,
      city,
      totalScore: 4.9,
      url: "https://maps.example/one",
    },
    {
      title: `${businessType} ${city} two`,
      email: `two-${base}@example.com`,
      city,
      totalScore: 4.6,
      url: "https://maps.example/two",
    },
    {
      // Shared role mailbox (info@, sales@, info-pune@): rejected by the quality check.
      title: `${businessType} ${city} front desk`,
      email: `info-${base}@example.com`,
      city,
      totalScore: 4.7,
      url: "https://maps.example/role",
    },
    {
      // Own custom domain: not a lead.
      title: `${businessType} ${city} has-site`,
      email: `site-${base}@example.com`,
      city,
      totalScore: 4.8,
      website: "https://owns-a-website.com",
    },
    {
      // Below the 4.5 rating floor: not a lead.
      title: `${businessType} ${city} low-rated`,
      email: `low-${base}@example.com`,
      city,
      totalScore: 4.1,
    },
    {
      // Already emailed (casing deliberately different in the sheet).
      title: "Already Contacted Co",
      email: "Already@Example.com",
      city: "pune",
      totalScore: 4.9,
      url: "https://maps.example/already",
    },
    {
      // Previously failed: must be retried, in place.
      title: "Failed Earlier Co",
      email: "retry@example.com",
      city: "chennai",
      totalScore: 4.7,
      url: "https://maps.example/retry",
    },
    {
      // Used by the send-failure scenario.
      title: "Broken Send Co",
      email: "broken@example.com",
      city: "mumbai",
      totalScore: 4.8,
      url: "https://maps.example/broken",
    },
    {
      // Non-ASCII business name, for RFC 2047 subject encoding.
      title: "शर्मा डेंटल क्लिनिक",
      email: "sharma@example.com",
      city: "pune",
      totalScore: 4.9,
      url: "https://maps.example/sharma",
    },
  ];

  if (contactDetails) return places;
  return places.map(({ email, ...place }) => place);
}

/**
 * In-memory Apify + Sheets + Gmail backend. Every outbound request from the
 * Worker is served here; anything unexpected throws so tests fail loudly.
 */
export function createBackend({
  leads = [
    LEAD_HEADER,
    leadRow({ name: "Already Contacted Co", email: "already@example.com", city: "pune", emailSent: "Yes" }),
    leadRow({ name: "Failed Earlier Co", email: "retry@example.com", city: "chennai", businessType: "dental", emailSent: "No", regionalLanguage: "Tamil" }),
    leadRow({ name: "Broken Send Co", email: "broken@example.com", city: "mumbai", emailSent: "No" }),
  ],
  dailyRuns = [RUN_HEADER],
  failSends = [],
} = {}) {
  const mails = [];
  const apify = [];
  // Tracks how many Apify searches the Worker has in flight at once.
  const apifyStats = { inFlight: 0, peak: 0 };
  // Every outbound request the Worker makes, for the subrequest budget check.
  let requestCount = 0;
  const writes = { appendedLeads: [], appendedRuns: [], updated: [] };
  const json = (body, status = 200) =>
    new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });

  const backend = {
    leads,
    dailyRuns,
    mails,
    apify,
    apifyStats,
    get requestCount() {
      return requestCount;
    },
    writes,
    failSends,
    fetch: undefined,
    install() {
      globalThis.fetch = backend.fetch;
    },
  };

  backend.fetch = async (input, init = {}) => {
    requestCount += 1;
    const url = typeof input === "string" ? input : input.url;
    const method = (init.method ?? "GET").toUpperCase();
    const { hostname, pathname } = new URL(url);
    const path = decodeURIComponent(pathname);

    if (hostname === "oauth2.googleapis.com") {
      return json({ access_token: "test-token", expires_in: 3600 });
    }

    if (hostname === "api.apify.com") {
      const body = JSON.parse(init.body);
      const queries = body.searchQueries ?? [];
      const city = (queries[0] ?? "").split(" in ").pop() ?? "";
      const contactDetails = body.contactDetails === true;
      apify.push({ queries, city, language: body.languageCode, country: body.country, body });

      // Simulated latency makes the request overlap observable: a sequential
      // implementation never sees two calls in flight, a capped pool sees
      // exactly the cap.
      apifyStats.inFlight += 1;
      apifyStats.peak = Math.max(apifyStats.peak, apifyStats.inFlight);
      try {
        await new Promise((resolve) => setTimeout(resolve, 5));
      } finally {
        apifyStats.inFlight -= 1;
      }

      // One dataset item per (query, place), tagged with the query that found it.
      return json(
        queries.flatMap((query) => {
          const businessType = query.split(" in ")[0];
          return defaultPlaces(businessType, city, contactDetails).map((place) => ({
            ...place,
            searchQuery: query,
          }));
        })
      );
    }

    if (hostname === "gmail.googleapis.com") {
      const { raw } = JSON.parse(init.body);
      const mime = Buffer.from(raw, "base64url").toString("utf8");
      const headerBlock = mime.split("\r\n\r\n")[0];
      const to = (headerBlock.match(/^To: (.+)$/m) ?? [])[1];
      if (backend.failSends.includes(to)) {
        return new Response("send quota exceeded", { status: 500 });
      }
      const encoded = mime.split("\r\n\r\n").slice(1).join("\r\n\r\n");
      mails.push({
        to,
        raw,
        mime,
        headers: headerBlock,
        subject: (headerBlock.match(/^Subject: (.+)$/m) ?? [])[1],
        body: Buffer.from(encoded.replace(/\r\n/g, ""), "base64").toString("utf8"),
      });
      return json({ id: `message-${mails.length}` });
    }

    if (hostname === "sheets.googleapis.com") {
      if (method === "GET" && path.endsWith("/values/Leads!A:K")) {
        return json({ values: leads });
      }
      if (method === "GET" && path.endsWith("/values/Daily Runs!A:E")) {
        return json({ values: dailyRuns });
      }
      if (method === "POST" && path.endsWith(":append")) {
        const rows = JSON.parse(init.body).values;
        if (path.includes("Leads!")) {
          leads.push(...rows);
          writes.appendedLeads.push(...rows);
        } else {
          dailyRuns.push(...rows);
          writes.appendedRuns.push(...rows);
        }
        return json({ updates: { updatedRows: rows.length } });
      }
      if (method === "PUT") {
        const range = path.split("/values/")[1].split("?")[0];
        const rowNumber = Number((range.match(/^Leads!A(\d+):K\d+$/) ?? [])[1]);
        const values = JSON.parse(init.body).values[0];
        if (rowNumber) leads[rowNumber - 1] = values;
        writes.updated.push({ range, rowNumber, values });
        return json({ updatedRows: 1 });
      }
      if (method === "GET") return json({ properties: { title: "India Lead Sheet" } });
    }

    throw new Error(`unexpected request from the Worker: ${method} ${url}`);
  };

  return backend;
}

/** Drive the Worker as a client would, keeping per-run send lists separate. */
export async function createApi(backend, env = {}) {
  const app = await loadWorker();
  backend.install();
  // Worker modules are cached across tests: reset module-level state so each
  // scenario has its own suppression list, delivery ledger and daily budget.
  await app.fetch(new Request("https://worker.test/api/test/reset", { method: "POST" }), {
    ENABLE_TEST_ENDPOINTS: "true",
  });
  const envVars = {
    GOOGLE_SHEET_ID: "test-sheet",
    APIFY_TOKEN: "test-apify",
    ALLOW_MEMORY_STATE: "true",
    MAX_SENDS_PER_RUN: "1000",
    MAX_SENDS_PER_DAY: "1000",
    APIFY_MAX_PLACES_PER_QUERY: "30",
    APIFY_MAX_CITIES: "11",
    ...env,
  };

  const call = async (path, init) => {
    const response = await app.fetch(new Request(`https://worker.test${path}`, init), envVars);
    const text = await response.text();
    return { status: response.status, body: text ? JSON.parse(text) : null };
  };

  const authorized = { headers: { Authorization: "Bearer test-token" } };

  return {
    target: (previousCount) => call(`/api/pipeline/target?previousCount=${previousCount}`),
    status: () => call("/api/pipeline/status", authorized),
    run: async () => {
      const start = backend.mails.length;
      const result = await call("/api/pipeline/run", { ...authorized, method: "POST" });
      return {
        ...result,
        skipped: result.body?.skipped ?? [],
        mails: backend.mails.slice(start),
      };
    },
    /** Drive a Cron Trigger invocation with the same env as the HTTP calls. */
    cron: async (overrides = {}) => {
      const start = backend.mails.length;
      await app.scheduled(
        { cron: "30 0 * * *", scheduledTime: Date.now() },
        { ...envVars, ...overrides },
        { waitUntil() {}, passThroughOnException() {} }
      );
      return { mails: backend.mails.slice(start) };
    },
    request: call,
  };
}
