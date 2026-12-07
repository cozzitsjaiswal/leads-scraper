import { sha256 } from "../lib/util";

export type GmailToken = {
  accessToken: string;
  expiresAt: number;
};

type TokenResponse = {
  access_token?: string;
  expires_in?: number;
};

const tokenCache = new Map<string, GmailToken>();

/** Exchange a refresh token for an access token, cached per credential hash. */
export async function getGmailAccessToken(
  refreshToken: string | undefined,
  clientId: string | undefined,
  clientSecret: string | undefined
): Promise<string | undefined> {
  if (!refreshToken || !clientId || !clientSecret) return undefined;

  const key = await sha256(`${refreshToken}:${clientId}:${clientSecret}`);
  const cached = tokenCache.get(key);
  if (cached && cached.expiresAt > Date.now() + 30_000) return cached.accessToken;

  const response = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      client_id: clientId,
      client_secret: clientSecret,
      refresh_token: refreshToken,
      grant_type: "refresh_token",
    }).toString(),
  });
  if (!response.ok) {
    const detail = (await response.text()).slice(0, 200);
    throw new Error(`Gmail token refresh failed (${response.status}): ${detail}`);
  }

  const data = (await response.json()) as TokenResponse;
  if (!data.access_token) throw new Error("Gmail token refresh returned no access token");
  tokenCache.set(key, {
    accessToken: data.access_token,
    expiresAt: Date.now() + (data.expires_in ?? 3600) * 1000,
  });
  return data.access_token;
}
