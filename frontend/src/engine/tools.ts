/**
 * Context tools for the in-browser engine. Same contract as the MCP server's tools
 * (urbanrelay/mcp_server.py): weather and nearby schools/hospitals come from the real public APIs,
 * called from the visitor's browser; history and precedent come from real past service requests.
 */
import type { Category } from "../types";
import { haversine } from "./geo";

export type Fetch = (input: string, init?: RequestInit) => Promise<Response>;

export interface HistoryRecord {
  id: string;
  lat: number;
  lon: number;
  type: string;
  detail: string;
  category: Category;
  outcome: string; // outcome as known before the live window starts
  created_at: string;
}

class Breaker {
  failures = 0;
  openUntil = 0;
  constructor(private threshold = 3, private cooldownMs = 300_000, private now: () => number = Date.now) {}
  get open() {
    return this.now() < this.openUntil;
  }
  ok() {
    this.failures = 0;
  }
  fail() {
    this.failures += 1;
    if (this.failures >= this.threshold) {
      this.openUntil = this.now() + this.cooldownMs;
      this.failures = 0;
    }
  }
}

async function getJson(fetchFn: Fetch, url: string, init: RequestInit = {}, timeoutMs = 7000): Promise<unknown> {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetchFn(url, { ...init, signal: ctrl.signal });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } finally {
    clearTimeout(t);
  }
}

export interface Weather {
  temperature_c: number | null;
  precip_24h_mm: number | null;
  condition: string | null;
  freeze_thaw: boolean;
  freezing: boolean;
  observed_at: string;
}

const WMO: Record<number, string> = {
  0: "clear", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog", 51: "drizzle", 53: "drizzle",
  55: "drizzle", 61: "rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain", 71: "snow",
  73: "snow", 75: "heavy snow", 80: "showers", 81: "showers", 82: "violent showers", 95: "thunderstorm",
};

export class WeatherTool {
  private cache = new Map<string, Promise<Weather | null>>();
  readonly breaker = new Breaker();
  calls = 0;
  failures = 0;
  constructor(private fetchFn: Fetch, private enabled = true) {}

  at(lat: number, lon: number, when: Date = new Date()): Promise<Weather | null> {
    if (!this.enabled || this.breaker.open) return Promise.resolve(null);
    const la = Math.round(lat * 4) / 4;
    const lo = Math.round(lon * 4) / 4;
    const key = `${la},${lo},${when.toISOString().slice(0, 13)}`;
    const hit = this.cache.get(key);
    if (hit) return hit;
    const url =
      `https://api.open-meteo.com/v1/forecast?latitude=${la}&longitude=${lo}` +
      `&hourly=temperature_2m,precipitation,weather_code&past_days=2&forecast_days=1&timezone=UTC`;
    this.calls += 1;
    const p = getJson(this.fetchFn, url)
      .then((raw) => {
        this.breaker.ok();
        const h = (raw as { hourly?: Record<string, (number | string | null)[]> }).hourly;
        if (!h?.time?.length) return null;
        const target = when.toISOString().slice(0, 13) + ":00";
        let idx = (h.time as string[]).indexOf(target);
        if (idx < 0) idx = h.time.length - 1;
        const temps = (h.temperature_2m ?? []).slice(Math.max(0, idx - 47), idx + 1).filter((v): v is number => v != null);
        const precip = (h.precipitation ?? []).slice(Math.max(0, idx - 23), idx + 1).filter((v): v is number => v != null);
        const temp = (h.temperature_2m?.[idx] as number | null) ?? null;
        const code = (h.weather_code?.[idx] as number | null) ?? null;
        return {
          temperature_c: temp,
          precip_24h_mm: precip.length ? Math.round(precip.reduce((a, b) => a + b, 0) * 10) / 10 : null,
          condition: code == null ? null : WMO[code] ?? `code ${code}`,
          freeze_thaw: temps.length > 0 && Math.min(...temps) <= 0.5 && Math.max(...temps) > 0.5,
          freezing: temp != null && temp <= 0.5,
          observed_at: String(h.time[idx]),
        };
      })
      .catch(() => {
        this.failures += 1;
        this.breaker.fail();
        this.cache.delete(key);
        return null;
      });
    this.cache.set(key, p);
    return p;
  }
}

export interface Site {
  name: string;
  kind: string;
  distance_m: number;
}

const OVERPASS = [
  "https://overpass-api.de/api/interpreter",
  "https://overpass.kumi.systems/api/interpreter",
  "https://overpass.private.coffee/api/interpreter",
];
const KINDS = "school|hospital|clinic|kindergarten|fire_station|nursing_home|college";
const TILE = 0.02;

export interface SiteRecord {
  name: string;
  kind: string;
  lat: number;
  lon: number;
}

export class SitesTool {
  private tiles = new Map<string, Promise<SiteRecord[] | null>>();
  readonly breaker = new Breaker();
  calls = 0;
  failures = 0;
  /** With a bundled city facilities list, lookups never touch the network. */
  readonly bundled: boolean;
  constructor(private fetchFn: Fetch, private enabled = true, preloaded?: SiteRecord[] | null) {
    this.bundled = !!preloaded?.length;
    if (preloaded?.length) {
      const byTile = new Map<string, SiteRecord[]>();
      for (const s of preloaded) {
        const k = `${Math.floor(s.lat / TILE)},${Math.floor(s.lon / TILE)}`;
        byTile.set(k, [...(byTile.get(k) ?? []), s]);
      }
      for (const [k, v] of byTile) this.tiles.set(k, Promise.resolve(v));
    }
  }

  private tile(lat: number, lon: number) {
    const a = Math.floor(lat / TILE);
    const b = Math.floor(lon / TILE);
    const key = `${a},${b}`;
    if (this.bundled && !this.tiles.has(key)) return Promise.resolve([] as SiteRecord[]);
    const hit = this.tiles.get(key);
    if (hit) return hit;
    const s = a * TILE;
    const w = b * TILE;
    const q = `[out:json][timeout:20];nwr["amenity"~"^(${KINDS})$"](${s.toFixed(5)},${w.toFixed(5)},${(s + TILE).toFixed(5)},${(w + TILE).toFixed(5)});out center tags;`;
    const p = (async () => {
      for (const url of OVERPASS) {
        if (this.breaker.open) return null;
        this.calls += 1;
        try {
          const raw = (await getJson(
            this.fetchFn,
            url,
            { method: "POST", body: new URLSearchParams({ data: q }).toString(), headers: { "Content-Type": "application/x-www-form-urlencoded" } },
            9000,
          )) as { elements?: { lat?: number; lon?: number; center?: { lat: number; lon: number }; tags?: Record<string, string> }[] };
          this.breaker.ok();
          return (raw.elements ?? [])
            .map((el) => ({
              lat: el.lat ?? el.center?.lat,
              lon: el.lon ?? el.center?.lon,
              kind: el.tags?.amenity ?? "site",
              name: el.tags?.name ?? (el.tags?.amenity ?? "site").replace(/_/g, " "),
            }))
            .filter((s): s is { name: string; kind: string; lat: number; lon: number } => s.lat != null && s.lon != null);
        } catch {
          this.failures += 1;
          this.breaker.fail();
        }
      }
      this.tiles.delete(key);
      return null;
    })();
    this.tiles.set(key, p);
    return p;
  }

  async near(lat: number, lon: number, radiusM = 200): Promise<Site[] | null> {
    if (!this.enabled && !this.bundled) return null;
    const pad = radiusM / 111_000;
    const keys = new Set<string>();
    const lookups: Promise<SiteRecord[] | null>[] = [];
    for (const dl of [-pad, 0, pad])
      for (const dn of [-pad, 0, pad]) {
        const k = `${Math.floor((lat + dl) / TILE)},${Math.floor((lon + dn) / TILE)}`;
        if (!keys.has(k)) {
          keys.add(k);
          lookups.push(this.tile(lat + dl, lon + dn));
        }
      }
    const loaded = (await Promise.all(lookups)).filter((t): t is SiteRecord[] => t != null);
    if (!loaded.length) return null;
    const tile = loaded.flat();
    const seen = new Set<string>();
    return tile
      .map((s) => ({ name: s.name, kind: s.kind, distance_m: Math.round(haversine(lat, lon, s.lat, s.lon) * 10) / 10 }))
      .filter((s) => s.distance_m <= radiusM)
      .sort((a, b) => a.distance_m - b.distance_m)
      .filter((s) => (seen.has(s.name) ? false : (seen.add(s.name), true)))
      .slice(0, 8);
  }
}

/** Char n-gram vectors with cosine similarity: a light stand-in for the server's hashed n-gram memory. */
function grams(text: string): Map<string, number> {
  const m = new Map<string, number>();
  for (const word of text.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean)) {
    const w = ` ${word} `;
    for (let n = 3; n <= 5; n++) for (let i = 0; i + n <= w.length; i++) m.set(w.slice(i, i + n), (m.get(w.slice(i, i + n)) ?? 0) + 1);
  }
  return m;
}
function cosine(a: Map<string, number>, b: Map<string, number>, na: number, nb: number): number {
  let dot = 0;
  const [small, big] = a.size < b.size ? [a, b] : [b, a];
  for (const [k, v] of small) dot += v * (big.get(k) ?? 0);
  return na && nb ? dot / (na * nb) : 0;
}
const norm = (m: Map<string, number>) => Math.sqrt([...m.values()].reduce((s, v) => s + v * v, 0));

export class Memory {
  private vecs: { rec: HistoryRecord; v: Map<string, number>; n: number }[];
  constructor(private records: HistoryRecord[]) {
    this.vecs = records.map((rec) => {
      const v = grams(`${rec.type}: ${rec.detail}`);
      return { rec, v, n: norm(v) };
    });
  }
  add(rec: HistoryRecord) {
    this.records.push(rec);
    const v = grams(`${rec.type}: ${rec.detail}`);
    this.vecs.push({ rec, v, n: norm(v) });
  }
  locationHistory(lat: number, lon: number, radiusM = 60, before?: Date): HistoryRecord[] {
    return this.records.filter(
      (r) => haversine(lat, lon, r.lat, r.lon) <= radiusM && (!before || new Date(r.created_at) < before),
    );
  }
  similar(text: string, category?: Category, k = 5, minSim = 0.25) {
    const q = grams(text);
    const nq = norm(q);
    return this.vecs
      .filter((x) => !category || x.rec.category === category)
      .map((x) => ({ rec: x.rec, sim: cosine(q, x.v, nq, x.n) }))
      .filter((x) => x.sim >= minSim)
      .sort((a, b) => b.sim - a.sim)
      .slice(0, k);
  }
}
