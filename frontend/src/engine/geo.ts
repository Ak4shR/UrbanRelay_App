const R = 6_371_008.8;
const rad = (d: number) => (d * Math.PI) / 180;

export function haversine(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const dp = rad(lat2 - lat1);
  const dl = rad(lon2 - lon1);
  const a = Math.sin(dp / 2) ** 2 + Math.cos(rad(lat1)) * Math.cos(rad(lat2)) * Math.sin(dl / 2) ** 2;
  return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
}

/** Same urban travel estimate as the Python dispatcher: 1.35 detour factor plus 8 min overhead. */
export function travelMinutes(distanceM: number, speedKmh = 22, overheadMin = 8): number {
  return overheadMin + ((distanceM * 1.35) / 1000 / speedKmh) * 60;
}

export function validCoords(lat: number | null | undefined, lon: number | null | undefined): boolean {
  if (lat == null || lon == null || Number.isNaN(lat) || Number.isNaN(lon)) return false;
  if (lat === 0 && lon === 0) return false;
  return lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180;
}
