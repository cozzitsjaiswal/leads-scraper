/**
 * Pipeline backend for the self-hosted app: leads stored in SQLite and mail
 * sent through SMTP, implementing the same PipelineClient the Google/Sheets
 * version does so both share runSheetsPipeline (ledger, suppression, caps).
 */

import nodemailer, { type Transporter } from "nodemailer";
import type {
  PipelineClient,
  SheetDailyRun,
  SheetLead,
} from "../src/integrations/google-sheets.ts";
import type { SelfHostedConfig } from "./config.ts";
import type { SqliteStore } from "./sqlite-store.ts";


export class SmtpPipelineClient implements PipelineClient {
  constructor(
    private readonly store: SqliteStore,
    private readonly config: SelfHostedConfig,
    private readonly transport?: Transporter
  ) {}

  static createTransport(config: SelfHostedConfig): Transporter {
    if (config.smtpUrl) return nodemailer.createTransport(config.smtpUrl);
    return nodemailer.createTransport({
      host: config.smtpHost,
      port: config.smtpPort,
      secure: config.smtpSecure,
      auth: config.smtpUser ? { user: config.smtpUser, pass: config.smtpPass } : undefined,
    });
  }

  private get transporter(): Transporter {
    if (this.transport) return this.transport;
    if (!this.config.smtpHost || !this.config.smtpUser) {
      throw new Error("SMTP is not configured (SMTP_HOST / SMTP_USER / SMTP_PASS)");
    }
    return SmtpPipelineClient.createTransport(this.config);
  }

  async readPreviousLeads(): Promise<SheetLead[]> {
    return this.store.listLeads();
  }

  async sendGmail(to: string, subject: string, body: string): Promise<string> {
    const info = await this.transporter.sendMail({
      from: this.config.mailFrom,
      to,
      subject,
      text: body,
    });
    return String(info.messageId ?? `smtp-${Date.now()}`);
  }

  async writeLead(lead: SheetLead): Promise<void> {
    this.store.upsertLead(lead);
  }

  async updateLeadRow(_rowNumber: number, lead: SheetLead): Promise<void> {
    this.store.upsertLead(lead);
  }

  async recordDailyRun(run: SheetDailyRun): Promise<void> {
    this.store.recordDailyRun(run);
  }

  async checkForReplies(): Promise<{ email: string; business: string; status: string }[]> {
    // Replies arrive by mail; see /api/replies/sync in server.ts.
    return this.store.listRepliedLeads();
  }
}
