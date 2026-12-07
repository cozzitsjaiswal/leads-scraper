/**
 * Free business discovery with OpenStreetMap data through Nominatim.
 *
 * No API key, no per-result billing. Nominatim's usage policy allows a low
 * request rate, a real User-Agent and a contact address, so requests are
 * sequential with a delay between them.
 *
 * Trade-off: OSM rarely stores business email addresses. Leads come back with
 * `email` empty and are recorded as needing contact; the pipeline never emails
 * a lead without an address, so nothing is sent to a guessed mailbox.
 */

import { CITY_LANGUAGE_MAP, type DiscoveryCandidate } from "../src/discovery/business-discovery.ts";

export type OsmDiscoveryConfig = {
  endpoint: string;
  userAgent: string;
  contactEmail: string;
  minRating: number;
  /** Minimum pause between Nominatim calls, per its usage policy. */
  delayMs?: number;
  fetchImpl?: typeof fetch;
};

/** OSM tags worth searching, mapped to the pipeline's business types. */
const TYPE_QUERIES: Record<string, string[]> = {
  clinic: ["clinic"],
  hospital: ["hospital"],
  dental: ["dentist"],
  "eye-care": ["optician"],
  "car-workshop": ["car_repair"],
  detailing: ["car_wash"],
  retail: ["shop"],
  boutique: ["clothes"],
};

type NominatimPlace = {
  osm_type?: string;
  osm_id?: number;
  lat?: string;
  lon?: string;
  display_name?: string;
  name?: string;
  type?: string;
  category?: string;
  address?: Record<string, string>;
  extratags?: Record<string, string>;
};

const CITIES: Record<string, string> = {
  mumbai: "Mumbai, Maharashtra, India",
  pune: "Pune, Maharashtra, India",
  nagpur: "Nagpur, Maharashtra, India",
  bengaluru: "Bengaluru, Karnataka, India",
  "delhi-ncr": "New Delhi, Delhi, India",
  hyderabad: "Hyderabad, Telangana, India",
  ahmedabad: "Ahmedabad, Gujarat, India",
  surat: "Surat, Gujarat, India",
  chennai: "Chennai, Tamil Nadu, India",
  jaipur: "Jaipur, Rajasthan, India",
  chandigarh: "Chandigarh, India",
};

function cityLabel(city: string): string {
  return CITIES[city] ?? `${city}, India`;
}

function typeFromCategory(category: string): string | undefined {
  for (const [type, tags] of Object.entries(TYPE_QUERIES)) {
    if (tags.includes(category)) return type;
  }
  return undefined;
}

/** Best-effort public contact address from OSM tags (often absent). */
function emailFromTags(tags: Record<string, string> = {}): string {
  const direct = tags.email || tags["contact:email"];
  if (direct) return direct.split(";")[0].trim().toLowerCase();
  const site = tags.website || tags["contact:website"] || "";
  const match = site.match(/^mailto:([^\s?]+)/i);
  return match ? match[1].trim().toLowerCase() : "";
}

function sourceUrl(place: NominatimPlace): string {
  if (place.osm_type && place.osm_id) return `https://www.openstreetmap.org/${place.osm_type}/${place.osm_id}`;
  return "";
}

export async function searchCity(
  city: string,
  businessTypes: string[],
  config: OsmDiscoveryConfig
): Promise<DiscoveryCandidate[]> {
  const doFetch = config.fetchImpl ?? fetch;
  const categories = businessTypes.flatMap((type) => TYPE_QUERIES[type] ?? []);
  const seen = new Set<string>();
  const leads: DiscoveryCandidate[] = [];

  for (const category of categories) {
    const params = new URLSearchParams({
      q: `${category} in ${cityLabel(city)}`,
      format: "jsonv2",
      addressdetails: "1",
      extratags: "1",
      limit: String(20),
      countrycodes: "in",
    });

    const response = await doFetch(`${config.endpoint}/search?${params}`, {
      headers: {
        "User-Agent": config.userAgent,
        "Accept-Language": "en",
        From: config.contactEmail,
      },
    });
    if (!response.ok) {
      throw new Error(`Nominatim ${response.status}: ${(await response.text()).slice(0, 200)}`);
    }

    const places = (await response.json()) as NominatimPlace[];
    for (const place of places) {
      const businessType = typeFromCategory(place.category ?? place.type ?? "");
      if (!businessType) continue;
      const name = (place.name || place.display_name?.split(",")[0] || "").trim();
      if (!name) continue;
      const key = `${name.toLowerCase()}|${businessType}`;
      if (seen.has(key)) continue;
      seen.add(key);

      leads.push({
        businessName: name,
        email: emailFromTags(place.extratags),
        city,
        businessType,
        // OSM has no star ratings; 0 means "unknown" to the quality check.
        rating: 0,
        sourceUrl: sourceUrl(place),
        phone: place.extratags?.phone,
      });
    }

    if (config.delayMs !== 0) {
      await new Promise((resolve) => setTimeout(resolve, config.delayMs ?? 1100));
    }
  }

  return leads;
}

export async function discoverWithOsm(
  cities: string[],
  businessTypes: string[],
  config: OsmDiscoveryConfig,
  maxCities: number
): Promise<{ candidates: DiscoveryCandidate[]; citiesSearched: string[]; totalFound: number }> {
  const selected = cities.slice(0, maxCities);
  const all: DiscoveryCandidate[] = [];
  for (const city of selected) {
    try {
      all.push(...(await searchCity(city, businessTypes, config)));
    } catch (error) {
      console.error(`[Discovery] ${city} failed:`, error instanceof Error ? error.message : error);
    }
  }
  return {
    candidates: all,
    citiesSearched: [...new Set(all.map((lead) => lead.city))],
    totalFound: all.length,
  };
}

export { CITY_LANGUAGE_MAP };
