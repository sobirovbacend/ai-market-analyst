export type User = { username: string; role: string; csrf: string; timezone: string };

export type Change = {
  id: number;
  kind: string;
  title: string;
  competitor: string;
  details: string[];
  percent: number | null;
  url: string | null;
  created_at: string;
};

export type Overview = {
  today: Record<string, number>;
  changes: Change[];
  pending_matches: number;
  pending_prices: number;
  pending_images: number;
  own_products: number;
  channels: number;
  channels_with_errors: number;
  queued_posts: number;
  last_poll_at: string | null;
  checked_today: boolean;
  claude: { used: number; limit: number; paused_until: string | null };
  timezone: string;
};

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

let csrf = "";
export let timeZone = "Asia/Tashkent";

export function rememberUser(user: User): User {
  csrf = user.csrf;
  timeZone = user.timezone;
  return user;
}

async function send<T>(path: string, method: string, headers: Record<string, string>, body?: BodyInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method, body, headers: { ...headers, ...(method === "GET" ? {} : { "X-CSRF-Token": csrf }) },
    });
  } catch {
    throw new ApiError(0, "Dastur bilan aloqa yo'q. U ishlab turganini tekshiring.");
  }
  if (response.status === 204) return undefined as T;
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 401 && path !== "/login") window.dispatchEvent(new Event("signed-out"));
    const detail = typeof data?.detail === "string" ? data.detail : "Kutilmagan xato. Sahifani yangilang.";
    throw new ApiError(response.status, detail);
  }
  return data as T;
}

export function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  return body === undefined ? send<T>(path, method, {})
    : send<T>(path, method, { "Content-Type": "application/json" }, JSON.stringify(body));
}

export function sendFile<T>(path: string, file: File): Promise<T> {
  return send<T>(path, "POST", { "Content-Type": "application/octet-stream", "X-Filename": encodeURIComponent(file.name) }, file);
}

export type Market = {
  count: number; competitors: number; low: number | null; median: number | null; high: number | null;
  enough: boolean; percent: number | null;
};
export type Product = {
  id: number; name: string; category: string; price: number | null; currency: string; storage: string; condition: string;
  color: string; cost: number | null; url: string; archived: boolean; updated_at: string; missing: string[];
};
export type Rules = { stale_days: number; suspicious_percent: number; min_prices: number; min_competitors: number };
export type OfferRow = {
  id: number; name: string; competitor: string; competitor_id: number; price: number; currency: string | null;
  price_from: boolean; storage: string; condition: string; color: string; observed_at: string; url: string;
  status: string; approved: boolean;
};
export type Photo = { id: number; angle: string; color: string; width: number; height: number; small: boolean };
export type Listing = OfferRow & {
  images: number[];
  converted: number | null; rate: number | null; rate_date: string | null; used: boolean; historic: boolean; reasons: string[];
};
export type ProductDetail = {
  product: Product; market: Market; listings: Listing[]; trend: { percent: number; days: number; count: number } | null;
  own_history: { price: number; currency: string; since: string }[];
  margin: { amount: number; percent: number } | null;
  matches: { id: number; name: string; url: string | null; confirmed: boolean }[]; rules: Rules; images: Photo[];
};
export type Pair = { id: number; name: string; url: string | null };
export type PriceRow = {
  status: "expensive" | "question" | "cheapest" | "none"; product: Product; prices: Listing[]; competitors: number; found: number;
  profit: number | null; pending: Pair[]; rejected: Pair[]; skipped: (Listing & { total: number }) | null;
  advice: { status: string; gap: number | null; cheaper_count: number; suggested: number | null; loss: boolean; suggested_profit: number | null } | null;
};
export type Job = { state: "running" | "done" | "failed"; message: string } | null;
