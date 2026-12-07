/**
 * Pipeline behaviour tests: skip / retry / no-duplicate-send, real send
 * accounting, and MIME encoding for native-script copy.
 */

import assert from "node:assert/strict";
import test from "node:test";
import { createApi, createBackend } from "./harness.mjs";

test("run succeeds and the target ramps from the sheet row count", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const { status, body, mails } = await api.run();

  assert.equal(status, 200);
  assert.equal(body.success, true);
  assert.equal(body.previousLeadsCount, 3);
  assert.equal(body.target, Math.min(40, 3 * 5 + 5));
  assert.equal(body.day, 2);

  // Reported sends must correspond to messages Gmail actually accepted.
  assert.ok(mails.length > 0);
  assert.equal(body.emails.sent, mails.length);
  assert.equal(new Set(mails.map((mail) => mail.to)).size, mails.length);
  // Every pending lead is attempted once and records exactly one row: appended
  // when new, rewritten in place when the sheet already has the address.
  assert.equal(body.written + body.updated, body.emails.sent + body.emails.failed);
});

test("leads already marked Email Sent = Yes are never emailed again", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const { mails } = await api.run();

  assert.ok(!mails.some((mail) => mail.to === "already@example.com"));
  // The sheet row is left untouched: only emailed leads are excluded, not all rows.
  assert.equal(backend.leads[1][6], "Yes");
  assert.equal(backend.writes.updated.filter((write) => write.rowNumber === 2).length, 0);
});

test("a lead whose send failed earlier is retried and updated in place", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const { mails } = await api.run();

  assert.ok(mails.some((mail) => mail.to === "retry@example.com"));
  const updates = backend.writes.updated.filter((write) => write.values[1] === "retry@example.com");
  assert.equal(updates.length, 1, "one in-place update, no duplicate row");
  assert.equal(updates[0].range, "Leads!A3:K3");
  assert.equal(updates[0].values[6], "Yes");
  assert.ok(!backend.leads.some((row, index) => index > 0 && row[1] === "retry@example.com" && row[6] !== "Yes"));
});

test("a failed send is not reported as sent, is retried next run, then recorded", async () => {
  const backend = createBackend({ failSends: ["broken@example.com"] });
  const api = await createApi(backend);

  const first = await api.run();
  assert.ok(!first.mails.some((mail) => mail.to === "broken@example.com"));
  assert.equal(first.body.emails.sent, first.mails.length, "failed send is not counted");
  assert.deepEqual(first.body.failedEmails, ["broken@example.com"]);

  const brokenRow = backend.leads.find((row) => row[1] === "broken@example.com");
  assert.equal(brokenRow[6], "No", "failed send stays eligible for retry");

  const dailyRun = backend.dailyRuns[backend.dailyRuns.length - 1];
  assert.equal(Number(dailyRun[2]), first.mails.length);
  assert.match(String(dailyRun[4]), /send failure/);

  // Clear the upstream failure: the same lead must be picked up again.
  backend.failSends.length = 0;
  const second = await api.run();

  assert.ok(second.mails.some((mail) => mail.to === "broken@example.com"));
  assert.deepEqual(second.body.failedEmails, []);
  assert.equal(backend.leads.find((row) => row[1] === "broken@example.com")[6], "Yes");
});

test("no recipient is emailed twice across repeated runs", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const first = await api.run();
  const second = await api.run();
  const third = await api.run();

  const allRecipients = [...first.mails, ...second.mails, ...third.mails].map((mail) => mail.to);
  assert.ok(allRecipients.length > 0);
  assert.equal(new Set(allRecipients).size, allRecipients.length);

  // Later runs must only carry leads the earlier runs did not cover.
  const firstRecipients = new Set(first.mails.map((mail) => mail.to));
  assert.ok(second.mails.every((mail) => !firstRecipients.has(mail.to)));
  assert.equal(second.body.emails.sent, second.mails.length);
});

test("rows are appended with Email Sent = Yes and a daily run is recorded", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const { body, mails } = await api.run();

  assert.equal(body.written, backend.writes.appendedLeads.length);
  for (const row of backend.writes.appendedLeads) assert.equal(row[6], "Yes");
  assert.equal(Number(backend.dailyRuns.at(-1)[2]), mails.length);
  assert.equal(Number(backend.dailyRuns.at(-1)[1]), body.discovery.forToday);
  assert.ok(body.dailyRunsCount >= 1);
});

test("native-script copy survives MIME encoding", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const { mails } = await api.run();
  const mail = mails.find((candidate) => candidate.to === "sharma@example.com");
  assert.ok(mail, "non-ASCII business name was emailed");

  // Headers: MIME version, UTF-8 body, CRLF line endings only.
  assert.match(mail.headers, /MIME-Version: 1\.0/);
  assert.match(mail.headers, /Content-Type: text\/plain; charset="UTF-8"/);
  assert.equal((mail.mime.match(/\n/g) ?? []).length, (mail.mime.match(/\r\n/g) ?? []).length);

  // Subject: RFC 2047 encoded, and decodable back to the business name.
  assert.match(mail.subject, /^=\?UTF-8\?B\?.+\?=$/);
  const subject = Buffer.from(mail.subject.replace(/^=\?UTF-8\?B\?/, "").replace(/\?=$/, ""), "base64").toString("utf8");
  assert.match(subject, /शर्मा डेंटल क्लिनिक/);

  // Body: English half plus a Devanagari regional block, no transliteration left.
  assert.match(mail.body, /शर्मा डेंटल क्लिनिक/);
  const regional = mail.body.split("---")[1] ?? "";
  assert.match(regional, /[\u0900-\u097F]/);
  assert.doesNotMatch(regional, /Namaste|Namaskar|Hum aapki|Aap hamare/);
});

test("an ASCII subject is sent unencoded", async () => {
  const backend = createBackend();
  const api = await createApi(backend);

  const { mails } = await api.run();
  const ascii = mails.find((mail) => mail.to.includes("@example.com") && /Custom Website for/.test(mail.subject));

  assert.ok(ascii);
  assert.doesNotMatch(ascii.subject, /=\?UTF-8\?B\?/);
});
