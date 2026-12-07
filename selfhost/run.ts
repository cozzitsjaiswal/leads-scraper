/**
 * One discovery -> quality -> email -> record pass, shared by the dashboard
 * button, POST /api/pipeline/run and the built-in scheduler.
 */

import { runSheetsPipeline, type PipelineEmailContent } from "../src/integrations/google-sheets.ts";
import { prepareLeads } from "../src/discovery/lead-quality.ts";
import { assignRegionalLanguage } from "../src/discovery/business-discovery.ts";
import { generateBilingualEmail } from "../src/templates/bilingual-email.ts";
import { normalizeEmail, today } from "../src/lib/util.ts";
import { discoverWithOsm } from "./discovery-osm.ts";
import type { SelfHostedConfig } from "./config.ts";
import type { SqliteStore } from "./sqlite-store.ts";
import type { Transporter } from "nodemailer";
import { SmtpPipelineClient } from "./smtp-client.ts";

export type RunResult = {
  status: number;
  body: Record<string, unknown>;
};

/** Volume ramp-up: min(40, prev × 5 + 5) */
export function calculateTarget(previousCount: number): number {
  return Math.min(40, previousCount * 5 + 5);
}

export function dayNumber(previousCount: number): number {
  return previousCount === 0 ? 1 : Math.ceil(previousCount / 5) + 1;
}

export async function executeRun(
  store: SqliteStore,
  config: SelfHostedConfig,
  options: { dryRun?: boolean; transport?: Transporter } = {}
): Promise<RunResult> {
  const dryRun = options.dryRun ?? config.dryRun;
  if (config.killSwitch) {
    return { status: 503, body: { error: "Pipeline kill switch is active" } };
  }

  const started = Date.now();
  const client = new SmtpPipelineClient(store, config, options.transport);

  const previousLeads = await client.readPreviousLeads();
  const target = Math.min(calculateTarget(previousLeads.length), config.maxSendsPerRun);

  const { candidates, citiesSearched, totalFound } = await discoverWithOsm(
    config.enabledCities,
    config.enabledTypes,
    {
      endpoint: config.nominatimUrl,
      userAgent: config.userAgent,
      contactEmail: config.contactEmail,
      minRating: config.minRating,
    },
    config.maxDiscoveryCities
  );

  // Quality checks require an address, so no-address businesses are recorded
  // separately below; only leads with a mailbox go through the send pipeline.
  const prepared = prepareLeads(
    candidates.filter((candidate) => normalizeEmail(candidate.email)),
    { quality: config.enableQualityChecks, scoring: config.enableScoring }
  ).slice(0, target);

  const unreachable = candidates.filter((candidate) => !normalizeEmail(candidate.email));

  const dateContacted = today();
  const emails = new Map<string, PipelineEmailContent>();
  const targetLeads = [];
  const withoutEmail = [];

  for (const candidate of unreachable) {
    // OpenStreetMap usually has no address: keep the business as a lead to
    // contact another way, and never invent a mailbox to send to.
    const uniqueId = `${candidate.businessName.toLowerCase()}-${candidate.city}`;
    withoutEmail.push({ businessName: candidate.businessName, city: candidate.city, uniqueId });
    if (dryRun) continue;
    store.upsertLead({
      businessName: candidate.businessName,
      email: "",
      city: candidate.city,
      businessType: candidate.businessType,
      rating: candidate.rating,
      sourceUrl: candidate.sourceUrl,
      emailSent: 0,
      dateContacted: "",
      regionalLanguage: assignRegionalLanguage(candidate.city),
      replyStatus: "none",
      uniqueId,
    });
  }

  for (const candidate of prepared) {
    const email = normalizeEmail(candidate.email);
    if (await store.isSuppressed(email)) continue;

    const regionalLanguage = assignRegionalLanguage(candidate.city);
    emails.set(
      email,
      generateBilingualEmail(candidate.businessName, regionalLanguage, email, config.appOrigin)
    );
    targetLeads.push({
      businessName: candidate.businessName,
      email,
      city: candidate.city,
      businessType: candidate.businessType,
      rating: candidate.rating,
      sourceUrl: candidate.sourceUrl,
      emailSent: 0 as const,
      dateContacted,
      regionalLanguage,
      replyStatus: "none" as const,
      uniqueId: `${candidate.businessName.toLowerCase()}-${email}`,
    });
  }

  const result = await runSheetsPipeline(client, targetLeads, emails, {
    store,
    dryRun,
    maxSendsPerRun: config.maxSendsPerRun,
    maxSendsPerDay: config.maxSendsPerDay,
  });

  await store.appendRunObservation({
    at: new Date().toISOString(),
    runDate: dateContacted,
    dryRun,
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

  return {
    status: 200,
    body: {
      success: true,
      target,
      day: dayNumber(previousLeads.length),
      discovery: {
        totalFound,
        forToday: targetLeads.length,
        withoutEmail: withoutEmail.length,
        citiesSearched,
        source: "openstreetmap",
      },
      emails: { generated: emails.size, sent: result.newLeadsEmailed, failed: result.failedEmails.length },
      ...result,
      withoutEmailSample: withoutEmail.slice(0, 10),
    },
  };
}
