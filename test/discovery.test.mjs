/**
 * Discovery tests: city coverage, Apify locale codes, result filtering.
 */

import assert from "node:assert/strict";
import test from "node:test";
import { createApi, createBackend } from "./harness.mjs";

const EXPECTED_CITIES = [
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

const EXPECTED_LOCALES = {
  mumbai: "mr",
  pune: "mr",
  nagpur: "hi",
  bengaluru: "kn",
  "delhi-ncr": "hi",
  hyderabad: "te",
  ahmedabad: "gu",
  surat: "gu",
  chennai: "ta",
  jaipur: "hi",
  chandigarh: "hi",
};

test("every target city and business type is searched", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const { status, body } = await api.run();

  assert.equal(status, 200);
  const cities = [...new Set(backend.apify.map((call) => call.city))];
  assert.deepEqual(cities.sort(), [...EXPECTED_CITIES].sort());
  // One actor run per city, each carrying all 8 business types as searchQueries.
  assert.equal(backend.apify.length, EXPECTED_CITIES.length);

  for (const city of EXPECTED_CITIES) {
    const calls = backend.apify.filter((call) => call.city === city);
    assert.equal(calls.length, 1, `one actor run for ${city}`);
    const [call] = calls;
    assert.equal(call.queries.length, 8, `8 queries for ${city}`);
    const types = call.queries.map((query) => query.split(" in ")[0]);
    assert.equal(new Set(types).size, 8, `distinct types for ${city}`);
    assert.ok(call.queries.every((query) => query.endsWith(` in ${city}`)), `queries name ${city}`);
    assert.equal(call.country, "IN");
  }

  assert.equal(body.discovery.totalFound > 0, true);
});

test("a full run stays under the 50-subrequest limit", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  await api.run();

  // 11 Apify runs plus the Sheets reads and writes.
  assert.ok(backend.requestCount < 50, `run made ${backend.requestCount} requests`);
});

test("the request asks Apify for contact details, so leads reach the sheet with e-mails", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const { body } = await api.run();

  assert.ok(backend.apify.length > 0);
  for (const call of backend.apify) assert.equal(call.body.contactDetails, true);

  assert.ok(body.discovery.totalFound > 0);
  const savedEmails = backend.writes.appendedLeads.map((row) => row[1]);
  assert.ok(savedEmails.length > 0, "contact details produced lead rows");
  assert.ok(savedEmails.every((email) => typeof email === "string" && email.includes("@")));
});

test("APIFY_CONTACT_DETAILS=false turns the paid lookup off and discovery yields no leads", async () => {
  const backend = createBackend();
  const api = await createApi(backend, { APIFY_CONTACT_DETAILS: "false" });

  const { body, mails } = await api.run();

  assert.ok(backend.apify.length > 0);
  for (const call of backend.apify) assert.equal(call.body.contactDetails, false);

  // No contact lookup means no addresses, so nothing is discoverable,
  // nothing is written to the sheet and no mail goes out.
  assert.equal(body.discovery.totalFound, 0);
  assert.equal(body.emails.generated, 0);
  assert.equal(mails.length, 0);
  assert.deepEqual(backend.writes.appendedLeads, []);
});

test("Apify receives a locale code, not an English language name", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  await api.run();

  assert.equal(backend.apify.length, EXPECTED_CITIES.length);
  for (const call of backend.apify) {
    assert.match(call.language, /^[a-z]{2}$/, `${call.city} language must be an ISO code, saw ${call.language}`);
    assert.equal(call.language, EXPECTED_LOCALES[call.city], `locale for ${call.city}`);
  }
});

test("results with their own website or rating below 4.5 are dropped", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const { body, mails } = await api.run();

  const savedRows = backend.writes.appendedLeads;
  const savedEmails = savedRows.map((row) => row[1]);
  assert.ok(savedEmails.length > 0);
  assert.ok(savedEmails.every((email) => !email.startsWith("site-")), "custom-domain business excluded");
  assert.ok(savedEmails.every((email) => !email.startsWith("low-")), "low-rated business excluded");

  assert.ok(savedRows.every((row) => Number(row[4]) >= 4.5));
  assert.ok(savedRows.every((row) => row[5]), "source URL recorded");

  assert.ok(body.emails.generated > 0);
  assert.equal(new Set(savedEmails).size, savedEmails.length, "no duplicate lead rows");
  const recipients = new Set(mails.map((mail) => mail.to));
  assert.ok(
    savedEmails.every((email) => recipients.has(String(email).toLowerCase())),
    "every saved lead was actually emailed"
  );
});

test("Apify searches run concurrently but never above the Worker connection cap", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  await api.run();

  // Cloudflare Workers open at most 6 simultaneous outgoing connections.
  assert.equal(backend.apifyStats.peak, 6);
  assert.equal(backend.apifyStats.inFlight, 0, "every search settled");
});
