/**
 * Business Discovery - Lead Generation Pipeline
 *
 * Searches Google Maps for businesses across 11 Indian cities.
 * Filters: 4.5+ rating, no custom-domain website, 8 business types.
 *
 * Uses the Apify actor: plainrows/google-maps-businesses
 * Requires APIFY_TOKEN in the environment; returns [] when unset.
 */

export interface DiscoveryCandidate {
  businessName: string;
  email: string;
  city: string;
  businessType: string;
  rating: number;
  sourceUrl: string;
  phone?: string;
}

export const CITY_LANGUAGE_MAP: Record<string, string> = {
  mumbai: "Marathi",
  pune: "Marathi",
  nagpur: "Hindi",
  bengaluru: "Kannada",
  "delhi-ncr": "Hindi",
  hyderabad: "Telugu",
  ahmedabad: "Gujarati",
  surat: "Gujarati",
  chennai: "Tamil",
  jaipur: "Hindi",
  chandigarh: "Hindi",
};

export const BUSINESS_TYPES: Record<string, string> = {
  clinic: "clinic",
  hospital: "hospital",
  dental: "dentist",
  "eye-care": "eye doctor",
  "car-workshop": "car repair",
  detailing: "car detailing",
  retail: "store",
  boutique: "boutique",
};

export const TARGET_CITIES: Array<{ name: string; language: string }> = [
  { name: "mumbai", language: "Marathi" },
  { name: "pune", language: "Marathi" },
  { name: "nagpur", language: "Hindi" },
  { name: "bengaluru", language: "Kannada" },
  { name: "delhi-ncr", language: "Hindi" },
  { name: "hyderabad", language: "Telugu" },
  { name: "ahmedabad", language: "Gujarati" },
  { name: "surat", language: "Gujarati" },
  { name: "chennai", language: "Tamil" },
  { name: "jaipur", language: "Hindi" },
  { name: "chandigarh", language: "Hindi" },
];

export type DiscoveryOptions = {
  cities?: string[];
  businessTypes?: string[];
  maxCities?: number;
  maxPlacesPerQuery?: number;
};

export const APIFY_CONFIG = {
  actorId: "plainrows~google-maps-businesses",
  /** All searches are Indian cities; the actor's `country` sets the Maps edition. */
  country: "IN",
  minRating: 4.5,
  /** Kept at "any" so social/directory pages survive; only own domains are rejected client-side. */
  website: "any",
  /** Actor `maxPlacesPerQuery`; every place returned is billed. */
  placesPerQuery: 15,
  /**
   * Paid actor event: reads each business website for e-mails. The pipeline needs
   * an address per lead, so this stays on unless APIFY_CONTACT_DETAILS=false.
   */
  contactDetails: true,
  /**
   * Cloudflare Workers allow 6 simultaneous outgoing connections per invocation.
   * With one actor run per city that is two rounds for the 11 cities.
   */
  concurrency: 6,
};

/** APIFY_CONTACT_DETAILS env override; unset or empty keeps the config default. */
export function contactDetailsFromEnv(raw?: string): boolean {
  const value = (raw ?? "").trim();
  if (!value) return APIFY_CONFIG.contactDetails;
  return /^(1|true|yes|on)$/i.test(value);
}

/** Run `task` over `items` with at most `limit` promises in flight at a time. */
async function mapWithConcurrency<T, R>(
  items: readonly T[],
  limit: number,
  task: (item: T) => Promise<R>
): Promise<R[]> {
  const results = new Array<R>(items.length);
  let next = 0;

  const worker = async () => {
    while (next < items.length) {
      const index = next++;
      results[index] = await task(items[index]);
    }
  };

  const workers: Promise<void>[] = [];
  for (let i = 0; i < Math.min(limit, items.length); i += 1) workers.push(worker());
  await Promise.all(workers);

  return results;
}

export function assignRegionalLanguage(city: string): string {
  const key = city.toLowerCase().replace(/\s+/g, "-");
  return CITY_LANGUAGE_MAP[key] || "English";
}

/**
 * ISO 639-1 locale codes the Apify Google Maps actor expects in `language`.
 * It does not accept language names: passing "Marathi" silently falls back to
 * the default locale, so results ignore the city's language entirely.
 */
export const LANGUAGE_LOCALE_CODES: Record<string, string> = {
  English: "en",
  Hindi: "hi",
  Marathi: "mr",
  Gujarati: "gu",
  Kannada: "kn",
  Tamil: "ta",
  Telugu: "te",
};

export function localeCodeForCity(city: string): string {
  return LANGUAGE_LOCALE_CODES[assignRegionalLanguage(city)] ?? "en";
}

/** Raw Apify dataset item - field names vary by actor, so all are optional. */
interface ApifyPlace {
  title?: string;
  name?: string;
  email?: string;
  emails?: string[];
  city?: string;
  totalScore?: number;
  rating?: number;
  url?: string;
  googleMapsUrl?: string;
  website?: string;
  domain?: string;
  /** NONE | PLATFORM_PAGE | OWN_SITE */
  websiteType?: string;
  /** The query that returned this place, e.g. "dentist in pune". */
  searchQuery?: string;
  phone?: string;
}

function normalizePlace(
  place: ApifyPlace,
  searchCity: string,
  businessType: string
): DiscoveryCandidate | null {
  const businessName = (place.title || place.name || "").trim();
  const email = (place.email || place.emails?.[0] || "").trim().toLowerCase();
  if (!businessName || !email) return null;

  // Reject businesses that run their own domain; social/directory listings are
  // acceptable leads. The actor labels this directly in `websiteType`.
  if (place.websiteType === "OWN_SITE") return null;

  const website = (place.website || place.domain || "").toLowerCase();
  const isCustomDomain =
    website.length > 0 &&
    !/(facebook|instagram|linkedin|twitter|wa\.me|whatsapp|justdial|practo|sulekha|wixsite|sites\.google|business\.site|linktr\.ee)/.test(
      website
    );
  if (isCustomDomain) return null;

  return {
    businessName,
    email,
    city: (place.city || searchCity).trim().toLowerCase(),
    businessType,
    rating: place.totalScore ?? place.rating ?? 0,
    sourceUrl: place.url || place.googleMapsUrl || "",
    phone: place.phone,
  };
}

/**
 * Queries for one city, keyed by lower-cased query so each place's `searchQuery`
 * maps back to its business type. All 8 types go in a single actor run.
 */
function cityQueries(city: string, types: readonly string[]): Map<string, string> {
  return new Map(
    types
      .filter((type) => BUSINESS_TYPES[type])
      .map((type) => [type, BUSINESS_TYPES[type]])
      .map(([type, term]) => [`${term} in ${city}`.toLowerCase(), type])
  );
}

async function callApify(
  token: string,
  city: string,
  queries: Map<string, string>,
  contactDetails: boolean,
  maxPlacesPerQuery: number
): Promise<Array<{ place: ApifyPlace; businessType: string }>> {
  const input = {
    searchQueries: [...queries.keys()],
    country: APIFY_CONFIG.country,
    languageCode: localeCodeForCity(city),
    maxPlacesPerQuery,
    website: APIFY_CONFIG.website,
    minRating: APIFY_CONFIG.minRating,
    contactDetails,
  };

  const response = await fetch(
    `https://api.apify.com/v2/acts/${APIFY_CONFIG.actorId}/run-sync-get-dataset-items?token=${encodeURIComponent(token)}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    }
  );

  if (!response.ok) {
    const detail = await response.text();
    throw new Error(`Apify ${response.status}: ${detail.slice(0, 200)}`);
  }

  const items = (await response.json()) as unknown;
  const places = Array.isArray(items) ? (items as ApifyPlace[]) : [];

  return places.map((place) => ({
    place,
    businessType: queries.get((place.searchQuery ?? "").trim().toLowerCase()) ?? "other",
  }));
}

/** One actor run per city covering every business type. */
export async function searchBusinessesInCity(
  city: string,
  apifyToken?: string,
  contactDetails: boolean = APIFY_CONFIG.contactDetails,
  options: DiscoveryOptions = {}
): Promise<DiscoveryCandidate[]> {
  if (!apifyToken) return [];

  const types = options.businessTypes?.length ? options.businessTypes : Object.keys(BUSINESS_TYPES);
  const places = await callApify(
    apifyToken,
    city,
    cityQueries(city, types),
    contactDetails,
    options.maxPlacesPerQuery ?? APIFY_CONFIG.placesPerQuery
  );

  return places
    .map(({ place, businessType }) => normalizePlace(place, city, businessType))
    .filter((c): c is DiscoveryCandidate => c !== null && c.rating >= APIFY_CONFIG.minRating);
}

export async function runFullDiscovery(
  apifyToken?: string,
  contactDetails: boolean = APIFY_CONFIG.contactDetails,
  options: DiscoveryOptions = {}
): Promise<DiscoveryCandidate[]> {
  // One actor run per enabled city (8 search queries by default), with a small
  // pool capped at Cloudflare's 6 simultaneous outgoing connections.
  const allCities = options.cities?.length
    ? TARGET_CITIES.filter((city) => options.cities?.includes(city.name))
    : TARGET_CITIES;
  const cities = allCities.slice(0, options.maxCities ?? allCities.length);
  const errors: Record<string, string> = {};
  const batches = await mapWithConcurrency(cities, APIFY_CONFIG.concurrency, async (city) => {
    try {
      return await searchBusinessesInCity(city.name, apifyToken, contactDetails, options);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      errors[city.name] = message;
      console.error(`[Discovery] searches in ${city.name} failed:`, message);
      return [];
    }
  });

  const allCandidates = batches.flat();

  const seen = new Set<string>();
  return allCandidates.filter((c) => {
    const key = `${c.businessName.toLowerCase()}-${c.city}-${c.businessType.toLowerCase()}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function filterByTarget(
  candidates: DiscoveryCandidate[],
  targetCount: number
): DiscoveryCandidate[] {
  return candidates.slice(0, targetCount);
}

export async function discoverLeadsForToday(
  targetCount: number,
  apifyToken?: string,
  contactDetails: boolean = APIFY_CONFIG.contactDetails,
  options: DiscoveryOptions = {}
): Promise<{
  candidates: DiscoveryCandidate[];
  citiesSearched: string[];
  totalFound: number;
}> {
  const allCandidates = await runFullDiscovery(apifyToken, contactDetails, options);
  const todayCandidates = filterByTarget(allCandidates, targetCount);
  const citiesSearched = [...new Set(todayCandidates.map((c) => c.city))];

  return { candidates: todayCandidates, citiesSearched, totalFound: allCandidates.length };
}