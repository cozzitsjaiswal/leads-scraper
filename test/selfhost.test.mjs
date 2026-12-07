/**
 * Self-hosted stack tests: the SQLite StateStore, the SMTP pipeline client and
 * OpenStreetMap discovery. Everything runs locally: SQLite in a temp file, a
 * fake SMTP transport, and a stubbed Nominatim response.
 */

import assert from "node:assert/strict";
import test from "node:test";
import { build } from "esbuild";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const projectRoot = fileURLToPath(new URL("..", import.meta.url));
let modules;

/** Bundle the self-hosted entry points once; they import the shared src/ code. */
async function load() {
  if (modules) return modules;
  // Bundles live inside the project so bare imports (nodemailer) still resolve.
  const dir = await mkdtemp(join(projectRoot, ".selfhost-test-"));
  process.on("exit", () => rm(dir, { recursive: true, force: true }));
  const bundle = async (entry, name, external = ["node:sqlite", "nodemailer"]) => {
    const outfile = join(dir, `${name}.mjs`);
    await build({
      entryPoints: [new URL(`../selfhost/${entry}`, import.meta.url).pathname],
      bundle: true,
      format: "esm",
      platform: "node",
      external,
      outfile,
      logLevel: "silent",
    });
    return import(pathToFileURL(outfile).href);
  };
  modules = {
    run: await bundle("run.ts", "run"),
    store: await bundle("sqlite-store.ts", "store", ["node:sqlite"]),
    discovery: await bundle("discovery-osm.ts", "discovery", []),
  };
  return modules;
}

async function tempDb() {
  const dir = await mkdtemp(join(tmpdir(), "leadgen-db-"));
  return join(dir, "leadgen.sqlite");
}

function baseConfig(overrides = {}) {
  return {
    port: 3000,
    host: "127.0.0.1",
    appOrigin: "http://127.0.0.1:3000",
    databasePath: ":memory:",
    adminToken: "test-token",
    smtpHost: "smtp.test",
    smtpPort: 587,
    smtpSecure: false,
    smtpUser: "owner@test.in",
    smtpPass: "secret",
    mailFrom: "owner@test.in",
    nominatimUrl: "https://nominatim.test",
    userAgent: "test-agent",
    contactEmail: "test@test.in",
    dryRun: false,
    killSwitch: false,
    enableScheduler: false,
    enableQualityChecks: true,
    enableScoring: true,
    enableReplyTracking: true,
    maxSendsPerRun: 40,
    maxSendsPerDay: 40,
    maxDiscoveryCities: 11,
    maxPlacesPerQuery: 30,
    minRating: 4.5,
    enabledCities: ["pune"],
    enabledTypes: ["clinic"],
    scheduleHour: 6,
    scheduleMinute: 0,
    timezone: "Asia/Kolkata",
    ...overrides,
  };
}

/** Nominatim-shaped places: a named owner, a role mailbox, and no address. */
const PLACES = [
  {
    osm_type: "node",
    osm_id: 1,
    name: "Sharma Clinic",
    category: "clinic",
    type: "clinic",
    display_name: "Sharma Clinic, Pune",
    extratags: { email: "Dr.Rao@SharmaClinic.in", phone: "+91 90000 00000" },
  },
  {
    osm_type: "node",
    osm_id: 2,
    name: "Info Dental",
    category: "clinic",
    type: "clinic",
    display_name: "Info Dental, Pune",
    extratags: { email: "info@infodental.in" },
  },
  {
    osm_type: "node",
    osm_id: 3,
    name: "No Email Hospital",
    category: "clinic",
    type: "clinic",
    display_name: "No Email Hospital, Pune",
    extratags: {},
  },
];

/** Stub transport that records what would have been sent. */
function fakeTransport() {
  const mails = [];
  return {
    mails,
    transport: {
      async sendMail(message) {
        mails.push({ to: message.to, subject: message.subject, text: message.text });
        return { messageId: `smtp-${mails.length}` };
      },
    },
  };
}

/** Serve the same places for every Nominatim search and count the calls. */
function stubNominatim(places = PLACES) {
  const calls = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (input) => {
    calls.push(String(input));
    return new Response(JSON.stringify(places), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  return {
    calls,
    restore() {
      globalThis.fetch = original;
    },
  };
}

test("SQLite store keeps suppressions, ledger, caps and leads across restarts", async () => {
  const { store: storeModule } = await load();
  const path = await tempDb();

  const first = new storeModule.SqliteStore(path);
  await first.addSuppression("Info@Example.com", "opt_out");
  assert.equal(await first.isSuppressed("info@example.com"), true);
  await first.recordDelivery("lead@example.com", "2026-12-01", "m1");
  assert.equal(await first.hasDelivery("LEAD@example.com"), true);

  assert.equal(await first.reserveDailySend("2026-12-01", 1), true);
  assert.equal(await first.reserveDailySend("2026-12-01", 1), false, "the daily cap is enforced");
  await first.releaseDailySend("2026-12-01");
  assert.equal(await first.reserveDailySend("2026-12-01", 1), true, "a released slot is reusable");

  first.upsertLead({
    businessName: "Sharma Clinic",
    email: "dr.rao@sharmaclinic.in",
    city: "pune",
    businessType: "clinic",
    emailSent: 1,
    dateContacted: "2026-12-01",
    regionalLanguage: "Marathi",
    replyStatus: "none",
    uniqueId: "sharma",
  });
  first.close();

  // Reopening the same file must show the same durable state.
  const second = new storeModule.SqliteStore(path);
  assert.equal(await second.isSuppressed("info@example.com"), true);
  assert.equal(await second.hasDelivery("lead@example.com"), true);
  const leads = second.listLeads();
  assert.equal(leads.length, 1);
  assert.equal(leads[0].emailSent, 1);
  assert.equal((await second.stats()).deliveries, 1);
  second.close();
});

test("discovery keeps named owners and records no-address leads without inventing mailboxes", async () => {
  const { run, store: storeModule } = await load();
  const store = new storeModule.SqliteStore(":memory:");
  const nominatim = stubNominatim();
  const smtp = fakeTransport();

  try {
    const outcome = await run.executeRun(store, baseConfig(), { transport: smtp.transport });

    assert.equal(outcome.status, 200);
    assert.equal(outcome.body.discovery.totalFound, 3);
    assert.equal(outcome.body.discovery.withoutEmail, 1, "the hospital has no address");
    assert.equal(outcome.body.emails.generated, 1, "the role mailbox is filtered out");
    assert.equal(nominatim.calls.length, 1, "one query for the one enabled business type");
    assert.ok(nominatim.calls[0].includes("nominatim.test/search"));

    const leads = store.listLeads();
    assert.ok(leads.some((lead) => lead.email === "dr.rao@sharmaclinic.in"));
    assert.ok(!leads.some((lead) => lead.email === "info@infodental.in"), "role mailbox not stored");
    const unreachable = leads.find((lead) => lead.businessName === "No Email Hospital");
    assert.ok(unreachable, "the no-address business is still recorded as a lead");
    assert.equal(unreachable.email, "", "no mailbox is invented for it");
    assert.equal(smtp.mails.length, 1, "only the reachable lead is mailed");
  } finally {
    nominatim.restore();
    store.close();
  }
});

test("a dry run discovers and renders but writes nothing", async () => {
  const { run, store: storeModule } = await load();
  const store = new storeModule.SqliteStore(":memory:");
  const nominatim = stubNominatim();
  const smtp = fakeTransport();

  try {
    const outcome = await run.executeRun(store, baseConfig({ dryRun: true }), {
      dryRun: true,
      transport: smtp.transport,
    });
    assert.equal(outcome.body.dryRun, true);
    assert.equal(outcome.body.emails.generated, 1);
    assert.equal(outcome.body.emails.sent, 0);
    assert.equal(smtp.mails.length, 0);
    assert.equal(store.listLeads().length, 0, "a dry run leaves the database untouched");
    assert.equal((await store.stats()).deliveries, 0);
  } finally {
    nominatim.restore();
    store.close();
  }
});

test("a real send goes through SMTP once, then the ledger blocks a repeat", async () => {
  const { run, store: storeModule } = await load();
  const store = new storeModule.SqliteStore(":memory:");
  const nominatim = stubNominatim([PLACES[0]]);
  const smtp = fakeTransport();

  try {
    const first = await run.executeRun(store, baseConfig(), { transport: smtp.transport });
    assert.equal(first.body.emails.sent, 1);
    assert.equal(smtp.mails.length, 1);
    assert.equal(smtp.mails[0].to, "dr.rao@sharmaclinic.in");
    assert.equal(smtp.mails[0].subject, "Custom Website for Sharma Clinic - Free Preview Offer");
    assert.ok(smtp.mails[0].text.includes("http://127.0.0.1:3000/api/opt-out?email="));
    assert.equal(store.listLeads().filter((lead) => lead.emailSent === 1).length, 1);

    const second = await run.executeRun(store, baseConfig(), { transport: smtp.transport });
    assert.equal(second.body.emails.sent, 0, "the ledger prevents a repeat send");
    assert.equal(smtp.mails.length, 1);
    assert.ok(second.body.skipped.some((skip) => skip.reason === "already-emailed"));
  } finally {
    nominatim.restore();
    store.close();
  }
});

test("the daily cap applies to the self-hosted stack and a failed send frees its slot", async () => {
  const { run, store: storeModule } = await load();
  const store = new storeModule.SqliteStore(":memory:");
  const places = [
    PLACES[0],
    { ...PLACES[0], osm_id: 10, name: "Rao Dental", extratags: { email: "rao.dental@example.in" } },
    { ...PLACES[0], osm_id: 11, name: "Mehta Eye Care", extratags: { email: "mehta.eye@example.in" } },
  ];
  const nominatim = stubNominatim(places);

  let failNext = false;
  const mails = [];
  const transport = {
    async sendMail(message) {
      if (failNext) {
        failNext = false;
        throw new Error("smtp unavailable");
      }
      mails.push(message.to);
      return { messageId: `smtp-${mails.length}` };
    },
  };

  try {
    const capped = await run.executeRun(store, baseConfig({ maxSendsPerDay: 2 }), { transport });
    assert.equal(capped.body.emails.sent, 2);
    assert.equal(mails.length, 2);
    assert.ok(capped.body.skipped.some((skip) => skip.reason === "daily-cap"));

    // Next day's budget: a failed send must not consume the slot.
    store.db.exec("DELETE FROM daily_sends");
    failNext = true;
    const retried = await run.executeRun(store, baseConfig({ maxSendsPerDay: 1 }), { transport });
    assert.equal(retried.body.failedEmails.length, 1);
    assert.equal(await store.reserveDailySend("2099-01-01", 1), true, "the failed attempt freed its slot");
  } finally {
    nominatim.restore();
    store.close();
  }
});
