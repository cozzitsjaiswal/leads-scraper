/**
 * Google Sheets API Integration - Lead Generation Pipeline
 *
 * Uses the authenticated Gmail account OAuth token for all Sheets API ops.
 */

import type { StateStore } from "../state/store";
import { normalizeEmail, today } from "../lib/util";

/** Sheet range names (A-K columns for Leads, A-E for Daily Runs) */
const SHEET_RANGE_LEADS = "Leads!A:K";
const SHEET_RANGE_DAILY_RUNS = "Daily Runs!A:E";

/** Column indices (1-indexed for Google Sheets API) */
const COL = {
  BUSINESS_NAME: 1,
  EMAIL: 2,
  CITY: 3,
  BUSINESS_TYPE: 4,
  RATING: 5,
  SOURCE_URL: 6,
  EMAIL_SENT: 7,
  DATE_CONTACTED: 8,
  REPLY_STATUS: 9,
  REGIONAL_LANGUAGE: 10,
  FOLLOW_UP_DATE: 11,
} as const;

export interface SheetLead {
  businessName: string;
  email: string;
  city: string;
  businessType?: string;
  rating?: number;
  sourceUrl?: string;
  /** 1 = the email was accepted by Gmail, 0 = not sent (yet). */
  emailSent: 0 | 1;
  dateContacted: string;
  regionalLanguage: string;
  replyStatus: "none" | "positive" | "interested" | "negative";
  followUpDate?: string;
  uniqueId: string;
  /** Sheet row number (1-indexed, header row = 1) when read back from the sheet. */
  rowNumber?: number;
}

export interface SheetDailyRun {
  runDate: string;
  leadsTarget: number;
  leadsEmailed: number;
  citiesCovered: string;
  notes?: string;
}

/** Subject and body to send for one lead. */
export interface PipelineEmailContent {
  subject: string;
  body: string;
}

export type ReplyClassification = "opt_out" | "bounce" | "out_of_office" | "positive" | "negative" | "interested";

/**
 * What the send pipeline needs from its backend. The Google client implements
 * this; the self-hosted app implements it with SQLite + SMTP, so both run the
 * same tested pipeline (ledger, suppression, caps, retries).
 */
export interface PipelineClient {
  readPreviousLeads(): Promise<SheetLead[]>;
  sendGmail(to: string, subject: string, body: string): Promise<string>;
  writeLead(lead: SheetLead): Promise<void>;
  updateLeadRow(rowNumber: number, lead: SheetLead): Promise<void>;
  recordDailyRun(run: SheetDailyRun): Promise<void>;
  checkForReplies(): Promise<{ email: string; business: string; status: string }[]>;
}

export interface PipelineResult {
  previousLeadsCount: number;
  /** Messages Gmail actually accepted, not merely attempted. */
  newLeadsEmailed: number;
  written: number;
  updated: number;
  failedEmails: string[];
  citiesCovered: string;
  newReplies: { email: string; business: string; status: string }[];
  skipped: { email: string; reason: string }[];
  dryRun: boolean;
}

/** Error carrying the upstream HTTP status, so callers can map it to a response code. */
export class SheetsApiError extends Error {
  constructor(
    public status: number,
    message: string
  ) {
    super(message);
    this.name = "SheetsApiError";
  }
}

/** Base64 (standard alphabet) with 76-character line wrapping, per MIME. */
function encodeBase64(input: string): string {
  const bytes = new TextEncoder().encode(input);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/(.{76})/g, "$1\r\n");
}

/** Base64url for the Gmail `raw` field (no padding). */
function encodeBase64Url(input: string): string {
  const bytes = new TextEncoder().encode(input);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** RFC 2047 encode a header value when it contains non-ASCII characters. */
function encodeHeader(value: string): string {
  // eslint-disable-next-line no-control-regex
  if (/^[\x20-\x7e]*$/.test(value)) return value;
  const bytes = new TextEncoder().encode(value);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return `=?UTF-8?B?${btoa(binary)}?=`;
}

class GoogleSheetsClient implements PipelineClient {
  constructor(
    public accessToken: string,
    public spreadsheetId: string
  ) {}

  private async request<T>(
    path: string,
    init: { method?: string; body?: unknown } = {}
  ): Promise<T> {
    const url = path.startsWith("https://") ? path : `https://sheets.googleapis.com/v4${path}`;
    const response = await fetch(url, {
      method: init.method ?? "GET",
      headers: {
        Authorization: `Bearer ${this.accessToken}`,
        "Content-Type": "application/json",
      },
      body: init.body === undefined ? undefined : JSON.stringify(init.body),
    });

    if (!response.ok) {
      const raw = await response.text();
      // Google returns an HTML page for inaccessible spreadsheets; keep it out of the message.
      const detail = raw.trimStart().startsWith("<")
        ? "spreadsheet not found or not accessible"
        : raw.slice(0, 300);
      throw new SheetsApiError(response.status, `Sheets API ${response.status}: ${detail}`);
    }

    return (await response.json()) as T;
  }

  private toRow(lead: SheetLead): (string | number)[] {
    return [
      lead.businessName,
      lead.email,
      lead.city,
      lead.businessType ?? "",
      lead.rating ?? "",
      lead.sourceUrl ?? "",
      lead.emailSent ? "Yes" : "No",
      lead.dateContacted,
      lead.replyStatus,
      lead.regionalLanguage,
      lead.followUpDate ?? "",
    ];
  }

  async readPreviousLeads(): Promise<SheetLead[]> {
    const result = await this.request<{ values?: string[][] }>(
      `/spreadsheets/${this.spreadsheetId}/values/${SHEET_RANGE_LEADS}`
    );

    const rows = result.values ?? [];
    if (rows.length <= 1) return [];

    const leads: SheetLead[] = [];
    rows.slice(1).forEach((row, index) => {
      const email = row[COL.EMAIL - 1]?.toString().trim().toLowerCase();
      if (!email) return;

      leads.push({
        businessName: row[COL.BUSINESS_NAME - 1]?.toString().trim() ?? "",
        email,
        city: row[COL.CITY - 1]?.toString().trim() ?? "",
        businessType: row[COL.BUSINESS_TYPE - 1]?.toString().trim(),
        rating: row[COL.RATING - 1] ? parseFloat(row[COL.RATING - 1]) : undefined,
        sourceUrl: row[COL.SOURCE_URL - 1]?.toString().trim(),
        emailSent:
          row[COL.EMAIL_SENT - 1]?.toString().trim().toLowerCase() === "yes" ? 1 : 0,
        dateContacted: row[COL.DATE_CONTACTED - 1]?.toString().trim() ?? "",
        regionalLanguage: row[COL.REGIONAL_LANGUAGE - 1]?.toString().trim() ?? "",
        replyStatus: (row[COL.REPLY_STATUS - 1]?.toString().trim() ||
          "none") as SheetLead["replyStatus"],
        followUpDate: row[COL.FOLLOW_UP_DATE - 1]?.toString().trim(),
        uniqueId: `${row[COL.BUSINESS_NAME - 1]?.toString().trim() || "unknown"}-${email}`,
        rowNumber: index + 2,
      });
    });

    return leads;
  }

  async readDailyRuns(): Promise<SheetDailyRun[]> {
    const result = await this.request<{ values?: string[][] }>(
      `/spreadsheets/${this.spreadsheetId}/values/${SHEET_RANGE_DAILY_RUNS}`
    );

    return (result.values ?? [])
      .slice(1)
      .filter((row) => row[0]?.toString().trim())
      .map((row) => ({
        runDate: row[0].toString().trim(),
        leadsTarget: Number(row[1]) || 0,
        leadsEmailed: Number(row[2]) || 0,
        citiesCovered: row[3]?.toString().trim() ?? "",
        notes: row[4]?.toString().trim(),
      }));
  }

  async getSpreadsheetInfo(): Promise<{ title: string }> {
    const result = await this.request<{ properties?: { title?: string } }>(
      `/spreadsheets/${this.spreadsheetId}`
    );
    return { title: result.properties?.title ?? "Unknown" };
  }

  async checkForReplies(
    previousReplies: Set<string> = new Set()
  ): Promise<{ email: string; business: string; status: string }[]> {
    const leads = await this.readPreviousLeads();
    return leads
      .filter((lead) => lead.replyStatus !== "none" && !previousReplies.has(lead.email))
      .map((lead) => ({
        email: lead.email,
        business: lead.businessName,
        status: lead.replyStatus,
      }));
  }

  /**
   * Classify an inbound Gmail subject/body and persist the resulting sheet
   * status. The caller suppresses opt-outs and hard bounces.
   */
  async recordReply(email: string, subject: string, snippet = ""): Promise<ReplyClassification> {
    const text = `${subject} ${snippet}`;
    let status: ReplyClassification = "interested";
    if (/\b(opt[\s-]?out|unsubscribe|stop|remove me)\b/i.test(text)) status = "opt_out";
    else if (/\b(delivery failure|undeliverable|mail delivery|bounce)\b/i.test(text)) status = "bounce";
    else if (/\b(out of office|automatic reply|away)\b/i.test(text)) status = "out_of_office";
    else if (/\b(not interested|no thanks|remove)\b/i.test(text)) status = "negative";
    else if (/\b(yes|interested|please|preview|call me)\b/i.test(text)) status = "positive";

    const leads = await this.readPreviousLeads();
    const lead = leads.find((entry) => entry.email === email.trim().toLowerCase());
    if (lead?.rowNumber) {
      await this.updateLeadRow(lead.rowNumber, {
        ...lead,
        replyStatus: status === "out_of_office" ? "none" : status === "opt_out" || status === "bounce" || status === "negative" ? "negative" : "interested",
        followUpDate:
          status === "positive" || status === "interested"
            ? new Date(Date.now() + 24 * 60 * 60 * 1000).toISOString().split("T")[0]
            : "",
      });
    }
    return status;
  }

  /** Append one lead row to the Leads tab. */
  async writeLead(lead: SheetLead): Promise<void> {
    await this.request(
      `/spreadsheets/${this.spreadsheetId}/values/${SHEET_RANGE_LEADS}:append?valueInputOption=RAW`,
      { method: "POST", body: { values: [this.toRow(lead)] } }
    );
  }

  async batchWriteLeads(leads: SheetLead[]): Promise<void> {
    for (const lead of leads) {
      await this.writeLead(lead);
      await new Promise((resolve) => setTimeout(resolve, 300));
    }
  }

  /** Overwrite an existing lead row, e.g. to flip Email Sent to Yes after a send. */
  async updateLeadRow(rowNumber: number, lead: SheetLead): Promise<void> {
    const range = `Leads!A${rowNumber}:K${rowNumber}`;
    await this.request(
      `/spreadsheets/${this.spreadsheetId}/values/${range}?valueInputOption=RAW`,
      { method: "PUT", body: { values: [this.toRow(lead)] } }
    );
  }

  async recordDailyRun(run: SheetDailyRun): Promise<void> {
    await this.request(
      `/spreadsheets/${this.spreadsheetId}/values/${SHEET_RANGE_DAILY_RUNS}:append?valueInputOption=RAW`,
      {
        method: "POST",
        body: {
          values: [
            [run.runDate, run.leadsTarget, run.leadsEmailed, run.citiesCovered, run.notes ?? ""],
          ],
        },
      }
    );
  }

  /**
   * Send a Gmail message with the Gmail API, authorized by the same OAuth token.
   * The body is base64-transfer-encoded so regional non-ASCII copy survives.
   */
  async listRecentInbox(query: string, maxResults = 20): Promise<Array<{ id: string; subject: string; snippet: string; from: string }>> {
    const params = new URLSearchParams({ q: query, maxResults: String(maxResults) });
    const list = await this.request<{ messages?: { id: string }[] }>(
      `https://gmail.googleapis.com/gmail/v1/users/me/messages?${params}`
    );
    const messages = list.messages ?? [];
    const results: Array<{ id: string; subject: string; snippet: string; from: string }> = [];
    for (const message of messages) {
      const detail = await this.request<{
        snippet?: string;
        payload?: { headers?: { name: string; value: string }[] };
      }>(`https://gmail.googleapis.com/gmail/v1/users/me/messages/${message.id}`);
      const headers = detail.payload?.headers ?? [];
      const header = (name: string) => headers.find((entry) => entry.name.toLowerCase() === name)?.value ?? "";
      results.push({
        id: message.id,
        subject: header("subject"),
        snippet: detail.snippet ?? "",
        from: header("from"),
      });
    }
    return results;
  }

  async sendGmail(to: string, subject: string, body: string): Promise<string> {
    const mime = [
      `To: ${to}`,
      `Subject: ${encodeHeader(subject)}`,
      "MIME-Version: 1.0",
      'Content-Type: text/plain; charset="UTF-8"',
      "Content-Transfer-Encoding: base64",
      "",
      encodeBase64(body),
    ].join("\r\n");

    const response = await fetch(
      "https://gmail.googleapis.com/gmail/v1/users/me/messages/send",
      {
        method: "POST",
        headers: {
          Authorization: `Bearer ${this.accessToken}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ raw: encodeBase64Url(mime) }),
      }
    );

    if (!response.ok) {
      const raw = await response.text();
      throw new SheetsApiError(
        response.status,
        `Gmail API ${response.status}: ${raw.slice(0, 200)}`
      );
    }

    const result = (await response.json()) as { id?: string };
    return result.id ?? "unknown";
  }
}

export function createSheetsClient(
  spreadsheetId: string,
  accessToken: string
): GoogleSheetsClient {
  return new GoogleSheetsClient(accessToken, spreadsheetId);
}

/**
/**
 * Discover -> email -> record for one daily run.
 *
 * Only rows already marked Email Sent = Yes are excluded, so a lead whose send
 * failed is retried on the next run instead of being skipped forever. The row
 * for each lead records the real Gmail outcome.
 */
export type PipelineOptions = {
  /** Durable state for suppressions, the delivery ledger and the daily cap. */
  store: StateStore;
  dryRun?: boolean;
  maxSendsPerRun?: number;
  maxSendsPerDay?: number;
};

function addDays(date: string, days: number): string {
  const next = new Date(`${date}T00:00:00Z`);
  next.setUTCDate(next.getUTCDate() + days);
  return next.toISOString().split("T")[0];
}

export async function runSheetsPipeline(
  sheetsClient: PipelineClient,
  targetLeads: SheetLead[],
  emails: Map<string, PipelineEmailContent>,
  options: PipelineOptions
): Promise<PipelineResult> {
  const dryRun = options.dryRun === true;
  const store = options.store;
  const maxSendsPerRun = options.maxSendsPerRun ?? 40;
  const maxSendsPerDay = options.maxSendsPerDay ?? 40;
  const runDate = today();
  const previousLeads = await sheetsClient.readPreviousLeads();

  const emailedEmails = new Set(
    previousLeads.filter((lead) => lead.emailSent === 1).map((lead) => lead.email)
  );
  const rowByEmail = new Map<string, number>();
  for (const lead of previousLeads) {
    if (lead.rowNumber !== undefined && !rowByEmail.has(lead.email)) {
      rowByEmail.set(lead.email, lead.rowNumber);
    }
  }

  const seen = new Set<string>();
  const pending: SheetLead[] = [];
  const skipped: { email: string; reason: string }[] = [];
  for (const lead of targetLeads) {
    const email = normalizeEmail(lead.email);
    if (!email) continue;
    if (seen.has(email)) {
      skipped.push({ email, reason: "duplicate-in-batch" });
      continue;
    }
    seen.add(email);
    if (emailedEmails.has(email) || (await store.hasDelivery(email))) {
      skipped.push({ email, reason: "already-emailed" });
      continue;
    }
    if (await store.isSuppressed(email)) {
      skipped.push({ email, reason: "suppressed" });
      continue;
    }
    pending.push({ ...lead, email });
  }

  let sent = 0;
  let written = 0;
  let updated = 0;
  const failedEmails: string[] = [];

  for (const lead of pending) {
    const email = lead.email;
    if (sent >= maxSendsPerRun) {
      skipped.push({ email, reason: "run-cap" });
      continue;
    }

    const content = emails.get(email);
    let messageId: string | undefined;

    if (content && !dryRun) {
      // Take the daily slot before sending: the counter is shared state, so
      // reserving first is what keeps two overlapping runs inside the cap.
      if (!(await store.reserveDailySend(runDate, maxSendsPerDay))) {
        skipped.push({ email, reason: "daily-cap" });
        continue;
      }
      try {
        messageId = await sheetsClient.sendGmail(email, content.subject, content.body);
        await store.recordDelivery(email, runDate, messageId);
        sent += 1;
        console.log(`[Gmail] Sent ${messageId} to ${email}`);
      } catch (error) {
        await store.releaseDailySend(runDate);
        const message = error instanceof Error ? error.message : String(error);
        failedEmails.push(email);
        console.error(`[Gmail] Failed to send to ${email}: ${message}`);
        continue;
      }
    }

    if (dryRun) {
      written += 1;
      continue;
    }

    const row: SheetLead = {
      ...lead,
      emailSent: messageId ? 1 : 0,
      dateContacted: messageId ? runDate : lead.dateContacted,
      followUpDate: messageId ? addDays(runDate, 3) : lead.followUpDate,
    };

    try {
      const existingRow = rowByEmail.get(email);
      if (existingRow !== undefined) {
        await sheetsClient.updateLeadRow(existingRow, row);
        updated += 1;
      } else {
        await sheetsClient.writeLead(row);
        written += 1;
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      console.error(`[Sheets] Failed to record ${email}: ${message}`);
      if (!failedEmails.includes(email)) failedEmails.push(email);
    }
  }

  const citiesCovered = [...new Set(pending.map((lead) => lead.city))].join(", ");

  if (!dryRun) {
    await sheetsClient.recordDailyRun({
      runDate,
      leadsTarget: targetLeads.length,
      leadsEmailed: sent,
      citiesCovered,
      notes:
        failedEmails.length > 0
          ? `${failedEmails.length} send failure(s): ${failedEmails.join(", ")}`
          : "",
    });
  }

  return {
    previousLeadsCount: previousLeads.length,
    newLeadsEmailed: sent,
    written,
    updated,
    failedEmails,
    citiesCovered,
    newReplies: await sheetsClient.checkForReplies(),
    skipped,
    dryRun,
  };
}
