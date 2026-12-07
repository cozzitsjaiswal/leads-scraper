/**
 * Durable state tests: the D1 store is exercised against real SQLite (via
 * node:sqlite) through a minimal D1-shaped adapter, so the schema, upserts,
 * counter increments and run-log trimming are verified rather than mocked.
 */

import assert from "node:assert/strict";
import test from "node:test";
import { build } from "esbuild";
import { mkdtemp } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { DatabaseSync } from "node:sqlite";

let storeModule;

async function loadStore() {
  if (!storeModule) {
    const dir = await mkdtemp(join(tmpdir(), "leadgen-store-"));
    const outfile = join(dir, "store.mjs");
    await build({
      entryPoints: [new URL("../src/state/store.ts", import.meta.url).pathname],
      bundle: true,
      format: "esm",
      platform: "neutral",
      outfile,
      logLevel: "silent",
    });
    storeModule = await import(pathToFileURL(outfile).href);
  }
  return storeModule;
}

/** D1-shaped adapter over an in-memory SQLite database. */
function sqliteD1() {
  const db = new DatabaseSync(":memory:");
  const prepare = (sql) => {
    const statement = {
      sql,
      params: [],
      bind(...values) {
        statement.params = values;
        return statement;
      },
      async first() {
        return db.prepare(sql).get(...statement.params) ?? null;
      },
      async all() {
        return { results: db.prepare(sql).all(...statement.params) };
      },
      async run() {
        const info = db.prepare(sql).run(...statement.params);
        return { success: true, meta: { changes: Number(info.changes) } };
      },
    };
    return statement;
  };

  return {
    prepare,
    async batch(statements) {
      const results = [];
      db.exec("BEGIN");
      try {
        for (const statement of statements) {
          if (/^\s*select/i.test(statement.sql)) {
            results.push({ results: db.prepare(statement.sql).all(...statement.params) });
          } else {
            const info = db.prepare(statement.sql).run(...statement.params);
            results.push({ success: true, meta: { changes: Number(info.changes) } });
          }
        }
        db.exec("COMMIT");
      } catch (error) {
        db.exec("ROLLBACK");
        throw error;
      }
      return results;
    },
  };
}

function observation(index) {
  return {
    at: `2026-12-01T00:00:00.${String(index).padStart(3, "0")}Z`,
    runDate: "2026-12-01",
    dryRun: false,
    target: index,
    totalFound: 0,
    forToday: 0,
    cities: [],
    generated: 0,
    sent: 0,
    failed: 0,
    written: 0,
    updated: 0,
    skipped: 0,
    durationMs: 0,
  };
}

test("D1 store keeps suppressions, the delivery ledger and daily counts", async () => {
  const { D1Store } = await loadStore();
  const store = new D1Store(sqliteD1());

  assert.equal(await store.isSuppressed("Info@Example.com"), false);
  await store.addSuppression("Info@Example.com", "opt_out");
  await store.addSuppression("info@example.com", "manual");
  assert.equal(await store.isSuppressed("info@EXAMPLE.com"), true);
  const suppressions = await store.listSuppressions(10);
  assert.equal(suppressions.length, 1, "a repeat opt-out does not duplicate the row");
  assert.equal(suppressions[0].reason, "opt_out", "the first reason is kept");

  assert.equal(await store.hasDelivery("lead@example.com"), false);
  await store.recordDelivery("lead@example.com", "2026-12-01", "message-1");
  await store.recordDelivery("LEAD@example.com", "2026-12-05", "message-2");
  assert.equal(await store.hasDelivery("Lead@Example.com"), true);

  assert.equal(await store.reserveDailySend("2026-12-01", 2), true);
  assert.equal(await store.reserveDailySend("2026-12-01", 2), true);
  assert.equal(await store.reserveDailySend("2026-12-01", 2), false, "a full day refuses another slot");
  assert.equal(await store.reserveDailySend("2026-12-02", 2), true, "the budget is per day");

  await store.releaseDailySend("2026-12-01");
  assert.equal(await store.reserveDailySend("2026-12-01", 2), true, "a failed send gives its slot back");
  assert.equal(await store.reserveDailySend("2026-12-01", 2), false);
});

test("D1 store persists runtime toggles and trims the run log", async () => {
  const { D1Store } = await loadStore();
  const store = new D1Store(sqliteD1());

  assert.deepEqual(await store.getRuntimeConfig(), {});
  assert.deepEqual(await store.setRuntimeConfig({ dryRun: true }), { dryRun: true });
  assert.deepEqual(await store.setRuntimeConfig({ killSwitch: true, maxSendsPerDay: 5 }), {
    dryRun: true,
    killSwitch: true,
    maxSendsPerDay: 5,
  });
  assert.deepEqual(await store.getRuntimeConfig(), { dryRun: true, killSwitch: true, maxSendsPerDay: 5 });

  for (let index = 0; index < 105; index += 1) await store.appendRunObservation(observation(index));

  const runs = await store.listRunObservations(200);
  assert.equal(runs.length, 100, "only the newest 100 runs are kept");
  assert.equal(runs[0].target, 104, "the newest run is first");
  assert.equal(runs.at(-1).target, 5);
});

test("stateStore refuses to run without a durable binding", async () => {
  const { stateStore, StateStoreUnavailableError } = await loadStore();

  assert.throws(() => stateStore({}), StateStoreUnavailableError);

  const memory = stateStore({ ALLOW_MEMORY_STATE: "true" });
  await memory.addSuppression("x@example.com", "manual");
  assert.equal(await memory.isSuppressed("x@example.com"), true);
  await memory.reset();
  assert.equal(await memory.isSuppressed("x@example.com"), false);
});
