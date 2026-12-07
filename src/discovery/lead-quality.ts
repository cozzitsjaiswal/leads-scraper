import type { DiscoveryCandidate } from "./business-discovery";
import { ROLE_MAILBOXES } from "../config";

export type QualityCheck = {
  candidate: DiscoveryCandidate;
  accepted: boolean;
  reasons: string[];
};

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
const ROLE_WORD = new RegExp(`^(?:${ROLE_MAILBOXES.join("|")})\\d*$`);
const ROLE_ONLY = new RegExp(`^(?:${ROLE_MAILBOXES.join("|")})(?:[._+-]\\d+)?$`);
const NO_REPLY = /^(?:no|do[-._]?not)[-._]?reply$/;
const DISPOSABLE_DOMAINS = new Set([
  "mailinator.com",
  "10minutemail.com",
  "guerrillamail.com",
  "tempmail.com",
]);
const BUSINESS_TYPE_VALUE: Record<string, number> = {
  dental: 1.3,
  "eye-care": 1.2,
  clinic: 1.1,
  hospital: 1.1,
  boutique: 1,
  detailing: 1,
  "car-workshop": 0.95,
  retail: 0.9,
};
const CITY_VALUE: Record<string, number> = {
  mumbai: 1.2,
  "delhi-ncr": 1.2,
  bengaluru: 1.15,
  pune: 1.1,
  hyderabad: 1.1,
  chennai: 1.05,
  ahmedabad: 1,
  surat: 0.95,
  jaipur: 0.95,
  nagpur: 0.9,
  chandigarh: 0.9,
};

/**
 * Shared mailbox rather than a named person: a bare role word (info@, sales@),
 * a role word with a counter (info2@), or a role word as one token of a
 * dotted/dashed address (info.pune@, sales-india@).
 */
export function isRoleAddress(emailOrLocal: string): boolean {
  const local = (emailOrLocal.trim().toLowerCase().split("@")[0] ?? "").trim();
  if (!local) return false;
  if (ROLE_ONLY.test(local) || NO_REPLY.test(local)) return true;
  return local.split(/[._+-]+/).some((token) => ROLE_WORD.test(token));
}

export function checkLeadQuality(candidate: DiscoveryCandidate): QualityCheck {
  const email = candidate.email.trim().toLowerCase();
  const domain = email.split("@")[1] ?? "";
  const local = email.split("@")[0] ?? "";
  const reasons: string[] = [];

  if (!EMAIL_PATTERN.test(email)) reasons.push("invalid-email");
  if (DISPOSABLE_DOMAINS.has(domain)) reasons.push("disposable-email");
  if (isRoleAddress(local)) reasons.push("role-account");
  if (!candidate.sourceUrl) reasons.push("missing-source-url");
  if (!candidate.businessName.trim()) reasons.push("missing-business-name");
  // A missing rating (0) is unknown, not low: OpenStreetMap has no ratings.
  if (candidate.rating > 0 && candidate.rating < 4.5) reasons.push("low-rating");
  if (/\b(test|dummy|sample|unknown)\b/i.test(candidate.businessName)) reasons.push("suspicious-name");

  return { candidate, accepted: reasons.length === 0, reasons };
}

export function normalizeBusinessKey(candidate: DiscoveryCandidate): string {
  const name = candidate.businessName
    .toLowerCase()
    .replace(/\b(private|limited|llp|co|company|clinic|dentist|dentistry|hospital|store)\b/g, "")
    .replace(/[^a-z0-9\u0900-\u097f]/g, "");
  return `${name}|${candidate.city}|${candidate.email.trim().toLowerCase()}`;
}

export function scoreLead(candidate: DiscoveryCandidate): number {
  const type = BUSINESS_TYPE_VALUE[candidate.businessType] ?? 1;
  const city = CITY_VALUE[candidate.city] ?? 1;
  const rating = Math.max(0, candidate.rating - 4.5) / 0.5;
  const source = candidate.sourceUrl ? 0.1 : 0;
  return Number((type * city * (1 + rating * 0.2) + source).toFixed(4));
}

export function prepareLeads(
  candidates: DiscoveryCandidate[],
  options: { quality: boolean; scoring: boolean }
): DiscoveryCandidate[] {
  const accepted = options.quality ? candidates.filter((c) => checkLeadQuality(c).accepted) : candidates;
  const unique = new Map<string, DiscoveryCandidate>();
  for (const candidate of accepted) {
    const key = normalizeBusinessKey(candidate);
    if (!unique.has(key)) unique.set(key, candidate);
  }
  const leads = [...unique.values()];
  return options.scoring ? leads.sort((a, b) => scoreLead(b) - scoreLead(a)) : leads;
}
