/**
 * Hardening tests: dry run, suppression, delivery caps, scheduler, durable-state
 * gating and the lead quality filter.
 */

import assert from "node:assert/strict";
import test from "node:test";
import { createApi, createBackend } from "./harness.mjs";

test("dry run discovers and renders emails without sending or writing", async () => {
  const backend = createBackend();
  const api = await createApi(backend, { DRY_RUN: "true" });

  const { status, body, mails } = await api.run();

  assert.equal(status, 200);
  assert.equal(body.config.dryRun, true);
  assert.ok(body.discovery.totalFound > 0);
  assert.ok(body.emails.generated > 0);
  assert.equal(mails.length, 0);
  assert.deepEqual(backend.writes.appendedLeads, []);
  assert.deepEqual(backend.writes.updated, []);
  assert.deepEqual(backend.writes.appendedRuns, []);
});

test("opt-out link is included in the generated email", async () => {
  const backend = createBackend();
  const api = await createApi(backend, { OPT_OUT_BASE_URL: "https://example.in" });

  const { mails } = await api.run();

  assert.ok(mails.length > 0);
  assert.ok(mails[0].body.includes("https://example.in/api/opt-out?email="));
});

test("opt-out endpoint suppresses a recipient for later runs", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  await api.run();
  const target = backend.mails[0].to;

  const response = await api.request(`/api/opt-out?email=${encodeURIComponent(target)}`);
  assert.equal(response.status, 200);

  const check = await api.request("/api/ops/observability");
  assert.ok(check.body.suppressions.some((entry) => entry.email === target));

  const second = await api.run();
  assert.ok(!second.mails.some((mail) => mail.to === target), "opted-out recipient is skipped");
});

test("delivery ledger prevents duplicate sends across repeated runs", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const first = await api.run();
  const second = await api.run();

  assert.ok(first.mails.length > 0);
  const repeated = second.mails.filter((mail) => first.mails.some((prior) => prior.to === mail.to));
  assert.equal(repeated.length, 0, "the ledger prevents repeat sends");
  assert.ok(second.skipped.some((skip) => skip.reason === "already-emailed"));
});

test("daily send cap stops mail while discovery still runs", async () => {
  const backend = createBackend();
  const api = await createApi(backend, { MAX_SENDS_PER_DAY: "2" });

  const { body, mails } = await api.run();

  assert.equal(mails.length, 2);
  assert.ok(body.skipped.some((skip) => skip.reason === "daily-cap"));
});

test("overlapping runs cannot double-spend the daily cap", async () => {
  const backend = createBackend();
  const api = await createApi(backend, { MAX_SENDS_PER_DAY: "2", MAX_SENDS_PER_RUN: "1000" });

  const results = await Promise.all([api.run(), api.run()]);

  assert.equal(backend.mails.length, 2, "the shared daily budget is spent once");
  assert.equal(
    results.reduce((total, result) => total + result.body.emails.sent, 0),
    2,
    "the two runs together sent only the cap"
  );
  assert.ok(
    results.some((result) => result.skipped.some((skip) => skip.reason === "daily-cap")),
    "the run that lost the race records daily-cap"
  );
});

test("kill switch blocks a run before any outbound work", async () => {
  const backend = createBackend();
  const api = await createApi(backend, { KILL_SWITCH: "true" });

  const { status, body } = await api.run();

  assert.equal(status, 503);
  assert.match(body.error, /kill switch/i);
  assert.equal(backend.requestCount, 0);
});

test("reply sync classifies opt-outs and suppresses the sender", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  backend.fetch = ((original) => async (input, init = {}) => {
    const url = typeof input === "string" ? input : input.url;
    if (url.includes("/gmail/v1/users/me/messages?") && (init.method ?? "GET").toUpperCase() === "GET") {
      return new Response(JSON.stringify({ messages: [{ id: "m1" }, { id: "m2" }] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (url.includes("/messages/m1")) {
      return new Response(
        JSON.stringify({
          snippet: "Please remove me from your list",
          payload: {
            headers: [
              { name: "Subject", value: "Stop" },
              { name: "From", value: "Owner <retry@example.com>" },
            ],
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    if (url.includes("/messages/m2")) {
      return new Response(
        JSON.stringify({
          snippet: "Thanks, interested in a preview",
          payload: {
            headers: [
              { name: "Subject", value: "Re: Custom Website" },
              { name: "From", value: "Owner <sharma@example.com>" },
            ],
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }
    return original(input, init);
  })(backend.fetch);
  backend.install();

  const synced = await api.request("/api/replies/sync", {
    method: "POST",
    headers: { Authorization: "Bearer test-token" },
  });

  assert.equal(synced.status, 200, JSON.stringify(synced.body));
  assert.equal(synced.body.classified.find((item) => item.from === "retry@example.com").status, "opt_out");
  assert.equal(synced.body.classified.find((item) => item.from === "sharma@example.com").status, "positive");

  const observation = await api.request("/api/ops/observability");
  assert.ok(observation.body.suppressions.some((entry) => entry.email === "retry@example.com"));
});

test("the scheduled handler sends the daily run and records it", async () => {
  const backend = createBackend();
  const api = await createApi(backend, {
    ENABLE_SCHEDULER: "true",
    GMAIL_REFRESH_TOKEN: "test-refresh",
    GOOGLE_CLIENT_ID: "test-client",
    GOOGLE_CLIENT_SECRET: "test-secret",
  });

  const { mails } = await api.cron();

  assert.ok(mails.length > 0, "the cron run emailed leads");
  assert.ok(backend.dailyRuns.length > 1, "the cron run recorded a Daily Runs row");
  assert.equal(backend.leads.filter((row) => row[6] === "Yes").length, mails.length + 1);
});

test("the scheduled handler stays idle while the scheduler toggle is off", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  await api.cron();

  assert.equal(backend.requestCount, 0);
});

test("runs are refused when durable state has no DB binding", async () => {
  const backend = createBackend();
  const api = await createApi(backend, { ALLOW_MEMORY_STATE: "false" });

  const { status, body } = await api.run();

  assert.equal(status, 500);
  assert.match(body.error, /DB/);
  assert.equal(backend.requestCount, 0, "nothing left the Worker");
});

test("runtime toggles are stored durably and unknown keys are rejected", async () => {
  const backend = createBackend();
  const api = await createApi(backend);
  const json = { "Content-Type": "application/json" };

  const saved = await api.request("/api/ops/config", {
    method: "POST",
    headers: json,
    body: JSON.stringify({ killSwitch: true, maxSendsPerDay: 7, bogus: 1 }),
  });
  assert.equal(saved.status, 200);
  assert.deepEqual(saved.body.runtime, { killSwitch: true, maxSendsPerDay: 7 });
  assert.deepEqual(saved.body.rejected, ["bogus"]);

  const blocked = await api.run();
  assert.equal(blocked.status, 503, "the stored kill switch applies to the next run");
  assert.equal(backend.requestCount, 0);

  const cleared = await api.request("/api/ops/config", {
    method: "POST",
    headers: json,
    body: JSON.stringify({ killSwitch: false }),
  });
  assert.equal(cleared.body.runtime.killSwitch, false);
  assert.equal(cleared.body.runtime.maxSendsPerDay, 7, "earlier toggles survive");

  const after = await api.run();
  assert.equal(after.status, 200);
  assert.equal(after.mails.length, 7, "the stored daily cap applies");
});

test("role mailboxes are rejected by the quality check, and kept when it is off", async () => {
  const filtered = await createApi(createBackend());
  const first = await filtered.run();
  assert.ok(first.mails.length > 0);
  assert.ok(!first.mails.some((mail) => mail.to.startsWith("info-")), "role mailbox not emailed");

  const unfiltered = await createApi(createBackend(), { ENABLE_QUALITY_CHECKS: "false" });
  const second = await unfiltered.run();
  assert.ok(second.mails.some((mail) => mail.to.startsWith("info-")), "role mailbox kept when checks are off");
});
