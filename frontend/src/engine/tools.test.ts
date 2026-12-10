import { describe, expect, it } from "vitest";
import { Memory, SitesTool, WeatherTool } from "./tools";
import type { Fetch } from "./tools";

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

describe("context tools", () => {
  it("computes freeze-thaw and 24h rain from hourly weather, and caches per area and hour", async () => {
    let calls = 0;
    const now = new Date();
    const time = Array.from({ length: 48 }, (_, i) => new Date(now.getTime() - (47 - i) * 3600_000).toISOString().slice(0, 13) + ":00");
    const fetchFn: Fetch = async () => {
      calls++;
      return json({ hourly: { time, temperature_2m: time.map((_, i) => (i < 24 ? -2 : 3)), precipitation: time.map(() => 1), weather_code: time.map(() => 61) } });
    };
    const w = new WeatherTool(fetchFn);
    const out = await w.at(40.7, -73.9, now);
    expect(out?.freeze_thaw).toBe(true);
    expect(out?.precip_24h_mm).toBe(24);
    expect(out?.condition).toBe("rain");
    await w.at(40.71, -73.91, now);
    expect(calls).toBe(1);
  });

  it("opens a circuit breaker after repeated failures", async () => {
    let calls = 0;
    const w = new WeatherTool(async () => {
      calls++;
      return json({}, 503);
    });
    for (let i = 0; i < 6; i++) expect(await w.at(40 + i, -73, new Date())).toBeNull();
    expect(calls).toBe(3);
  });

  it("finds sites near a point and falls back to mirrors", async () => {
    const urls: string[] = [];
    const s = new SitesTool(async (url) => {
      urls.push(url);
      if (urls.length === 1) return json({}, 504);
      return json({ elements: [{ lat: 40.7001, lon: -73.9001, tags: { amenity: "school", name: "PS 1" } }, { center: { lat: 40.71, lon: -73.91 }, tags: { amenity: "hospital" } }] });
    });
    const near = await s.near(40.7, -73.9, 200);
    expect(near?.[0].name).toBe("PS 1");
    expect(near).toHaveLength(1);
    expect(urls.some((u) => u.includes("kumi"))).toBe(true);
  });

  it("answers from the bundled city facilities without any network call", async () => {
    let calls = 0;
    const s = new SitesTool(async () => {
      calls++;
      return json({}, 500);
    }, true, [{ name: "Stuyvesant High School", kind: "school", lat: 40.71795, lon: -74.0137 }]);
    expect((await s.near(40.71785, -74.01372, 200))?.[0].name).toBe("Stuyvesant High School");
    expect(await s.near(40.6, -73.8, 200)).toEqual([]);
    expect(calls).toBe(0);
  });

  it("recalls similar cases by category and finds location history", () => {
    const m = new Memory([
      { id: "1", lat: 40.7, lon: -73.9, type: "Street Condition", detail: "Pothole", category: "pothole_road", outcome: "repaired", created_at: "2026-01-01T00:00:00Z" },
      { id: "2", lat: 40.7001, lon: -73.9001, type: "Street Condition", detail: "Pothole", category: "pothole_road", outcome: "not_found", created_at: "2026-01-02T00:00:00Z" },
      { id: "3", lat: 41, lon: -73, type: "Street Light Condition", detail: "Street Light Out", category: "street_light", outcome: "repaired", created_at: "2026-01-03T00:00:00Z" },
    ]);
    expect(m.locationHistory(40.7, -73.9, 60)).toHaveLength(2);
    expect(m.locationHistory(40.7, -73.9, 60, new Date("2026-01-02T00:00:00Z"))).toHaveLength(1);
    const sim = m.similar("street condition pothole", "pothole_road");
    expect(sim).toHaveLength(2);
    expect(m.similar("pothole", "street_light")).toHaveLength(0);
  });
});
