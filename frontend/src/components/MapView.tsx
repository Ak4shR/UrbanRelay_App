import { FlyToInterpolator, type MapViewState, type PickingInfo } from "@deck.gl/core";
import { ArcLayer, ColumnLayer, PathLayer, ScatterplotLayer, TextLayer } from "@deck.gl/layers";
import DeckGL from "@deck.gl/react";
import "maplibre-gl/dist/maplibre-gl.css";
import { useEffect, useMemo, useState } from "react";
import type { Map as MaplibreMap } from "maplibre-gl";
import { Map as BaseMap } from "react-map-gl/maplibre";
import { ATTENTION, CATEGORY_HEX, CATEGORY_LABEL, LEVEL_HEX, categoryRgb, rgb } from "../lib/colors";
import { prefersReducedMotion, useClock } from "../lib/useClock";
import type { IncidentView, OrderView, ReportView, State } from "../state/reducer";
import type { Crew } from "../types";
import { travelMs } from "../engine/sandbox";

const STYLE = "https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json";
const PULSE_MS = 2600;
const P1_RING_MS = 1800;
const ARC_MS = 14000;

interface Props {
  state: State;
  selected: string | null;
  onSelect: (incidentId: string | null) => void;
  follow: boolean;
  placing: boolean;
  onPlace: (lat: number, lon: number) => void;
  draft: { lat: number; lon: number } | null;
  overviewTick: number;
  /** Simulation speed: vehicles travel faster at higher speeds. */
  speed?: number;
  /** Fly the camera to a point (tick changes each request). */
  flyTo?: { lat: number; lon: number; tick: number } | null;
}

interface Trip {
  order: OrderView;
  crew: Crew;
  path: [number, number][];
}

function overview(crews: Crew[]): MapViewState {
  const lats = crews.map((c) => c.lat);
  const lons = crews.map((c) => c.lon);
  const lat = lats.length ? (Math.min(...lats) + Math.max(...lats)) / 2 : 40.72;
  const lon = lons.length ? (Math.min(...lons) + Math.max(...lons)) / 2 : -73.95;
  return { latitude: lat - 0.02, longitude: lon + 0.02, zoom: 10.75, pitch: 55, bearing: -17, maxPitch: 75 };
}

function orderTravelMs(order: OrderView, speed: number): number {
  return travelMs(order.eta_minutes) / Math.max(0.25, speed);
}

function heightOf(inc: IncidentView): number {
  const score = inc.assessment?.score;
  if (inc.status === "resolved") return 60;
  return score == null ? 120 : 160 + score * 30;
}

function addBuildings(map: MaplibreMap) {
  try {
    if (map.getLayer("ur-buildings")) return;
    const sources = map.getStyle().sources ?? {};
    const source = Object.keys(sources).find((k) => (sources[k] as { type?: string }).type === "vector");
    if (!source) return;
    map.addLayer({
      id: "ur-buildings",
      type: "fill-extrusion",
      source,
      "source-layer": "building",
      minzoom: 12.5,
      paint: {
        "fill-extrusion-color": "#2b3037",
        "fill-extrusion-height": ["coalesce", ["get", "render_height"], ["get", "height"], 10],
        "fill-extrusion-base": ["coalesce", ["get", "render_min_height"], 0],
        "fill-extrusion-opacity": 0.82,
      },
    });
  } catch {
    // Different tile schema: the flat basemap still works.
  }
  try {
    map.setPaintProperty("background", "background-color", "#1c2025");
  } catch {
    /* layer name differs */
  }
}

export default function MapView({
  state,
  selected,
  onSelect,
  follow,
  placing,
  onPlace,
  draft,
  overviewTick,
  speed = 1,
  flyTo = null,
}: Props) {
  const now = useClock();
  const [view, setView] = useState<MapViewState>(() => overview(state.crews));
  const crewById = useMemo(() => Object.fromEntries(state.crews.map((c) => [c.id, c])), [state.crews]);

  // Recentre once crews (and therefore the city) are known.
  useEffect(() => {
    if (state.crews.length) setView(overview(state.crews));
  }, [state.crews]);

  useEffect(() => {
    if (overviewTick) {
      setView({ ...overview(state.crews), transitionDuration: prefersReducedMotion() ? 0 : 1800, transitionInterpolator: new FlyToInterpolator() });
    }
  }, [overviewTick, state.crews]);

  useEffect(() => {
    if (!flyTo) return;
    setView((v) => ({
      ...v,
      latitude: flyTo.lat,
      longitude: flyTo.lon,
      zoom: Math.max(v.zoom ?? 0, 14.2),
      pitch: 58,
      transitionDuration: prefersReducedMotion() ? 0 : 1600,
      transitionInterpolator: new FlyToInterpolator({ speed: 1.6 }),
    }));
  }, [flyTo]);

  // The one orchestrated move: glide to each new critical incident.
  useEffect(() => {
    if (!follow || !state.focus) return;
    const inc = state.incidents[state.focus.incidentId];
    if (!inc) return;
    setView((v) => ({
      ...v,
      latitude: inc.lat,
      longitude: inc.lon,
      zoom: 14.6,
      pitch: 62,
      bearing: ((v.bearing ?? 0) + 28) % 360,
      transitionDuration: prefersReducedMotion() ? 0 : 2400,
      transitionInterpolator: new FlyToInterpolator({ speed: 1.4 }),
    }));
  }, [follow, state.focus]); // eslint-disable-line react-hooks/exhaustive-deps

  const reports = useMemo(() => Object.values(state.reports).filter((r) => r.lat != null && r.lon != null), [state.reports]);
  const incidents = useMemo(() => Object.values(state.incidents), [state.incidents]);
  const trips = useMemo<Trip[]>(() => {
    const out: Trip[] = [];
    for (const o of Object.values(state.orders)) {
      const crew = o.crew_id ? crewById[o.crew_id] : undefined;
      if (!crew || o.status === "rejected" || o.status === "queued") continue;
      out.push({ order: o, crew, path: [[crew.lon, crew.lat], [o.lon, o.lat]] });
    }
    return out;
  }, [state.orders, crewById]);

  const fresh = reports.filter((r) => now - r.arrivedAt < PULSE_MS);
  const critical = incidents.filter((i) => i.assessment?.level === "P1" && i.status !== "resolved");
  const vehicles = trips
    .filter((t) => t.order.committedAt != null && t.order.status !== "completed")
    .map((t) => {
      const p = Math.min(1, (now - (t.order.committedAt ?? now)) / orderTravelMs(t.order, speed));
      const ease = 1 - Math.pow(1 - p, 2);
      const [[x0, y0], [x1, y1]] = t.path;
      return { ...t, progress: p, position: [x0 + (x1 - x0) * ease, y0 + (y1 - y0) * ease] as [number, number] };
    });

  const layers = [
    new PathLayer<Trip>({
      id: "routes",
      data: trips.filter((t) => t.order.status !== "completed"),
      getPath: (t) => t.path,
      getColor: (t) => rgb(LEVEL_HEX[t.order.level], 70),
      getWidth: 2,
      widthUnits: "pixels",
    }),
    new ScatterplotLayer<ReportView>({
      id: "reports",
      data: reports,
      getPosition: (r) => [r.lon as number, r.lat as number],
      getRadius: 30,
      radiusMinPixels: 2.5,
      radiusMaxPixels: 7,
      getFillColor: (r) =>
        r.intake && !r.intake.valid ? [120, 120, 120, 90] : categoryRgb(r.intake?.category, r.incidentId ? 150 : 230),
      updateTriggers: { getFillColor: [state.reports] },
    }),
    new ScatterplotLayer<ReportView>({
      id: "arrivals",
      data: fresh,
      getPosition: (r) => [r.lon as number, r.lat as number],
      getRadius: (r) => 40 + ((now - r.arrivedAt) / PULSE_MS) * 520,
      stroked: true,
      filled: false,
      lineWidthMinPixels: 1.5,
      getLineColor: (r) => [236, 234, 228, Math.max(0, 220 * (1 - (now - r.arrivedAt) / PULSE_MS))],
      updateTriggers: { getRadius: now, getLineColor: now },
    }),
    new ColumnLayer<IncidentView>({
      id: "incidents",
      data: incidents,
      diskResolution: 6,
      radius: 115,
      extruded: true,
      pickable: true,
      // Tall at city scale, modest at street scale so columns don't tower over the block.
      elevationScale: Math.max(0.22, Math.min(1, (14.6 - (view.zoom ?? 11)) / 3.5)),
      getPosition: (i) => [i.lon, i.lat],
      getElevation: (i) => heightOf(i),
      getFillColor: (i) =>
        i.status === "resolved"
          ? [90, 98, 108, 120]
          : i.status === "rejected"
            ? [90, 98, 108, 160]
            : categoryRgb(i.category, selected === i.id ? 255 : 215),
      getLineColor: [255, 255, 255, 60],
      transitions: { getElevation: { duration: prefersReducedMotion() ? 0 : 900 } },
      updateTriggers: { getElevation: [state.incidents], getFillColor: [state.incidents, selected] },
      onClick: (info: PickingInfo<IncidentView>) => onSelect(info.object?.id ?? null),
    }),
    new ScatterplotLayer<IncidentView>({
      id: "critical-rings",
      data: critical,
      getPosition: (i) => [i.lon, i.lat],
      getRadius: (i) => 110 + (((now + i.lat * 1e5) % P1_RING_MS) / P1_RING_MS) * 260,
      stroked: true,
      filled: false,
      lineWidthMinPixels: 2,
      getLineColor: (i) => {
        const phase = ((now + i.lat * 1e5) % P1_RING_MS) / P1_RING_MS;
        return rgb(ATTENTION, Math.round(230 * (1 - phase)));
      },
      updateTriggers: { getRadius: now, getLineColor: now },
    }),
    new ArcLayer<Trip>({
      id: "dispatch-arcs",
      data: trips.filter(
        (t) =>
          t.order.status === "pending_approval" ||
          (t.order.status !== "completed" &&
            (t.order.level === "P1" || (t.order.committedAt != null && now - t.order.committedAt < ARC_MS))),
      ),
      getSourcePosition: (t) => [t.crew.lon, t.crew.lat],
      getTargetPosition: (t) => [t.order.lon, t.order.lat],
      getSourceColor: (t) => rgb(t.order.status === "pending_approval" ? ATTENTION : "#eceae4", 120),
      getTargetColor: (t) => rgb(t.order.status === "pending_approval" ? ATTENTION : LEVEL_HEX[t.order.level], 230),
      getHeight: 0.35,
      getWidth: (t) => (t.order.level === "P1" ? 3 : 1.6),
      widthUnits: "pixels",
      updateTriggers: { getSourceColor: [state.orders], getTargetColor: [state.orders] },
      transitions: { getWidth: 300 },
    }),
    new ScatterplotLayer<Crew>({
      id: "depots",
      data: state.crews,
      getPosition: (c) => [c.lon, c.lat],
      getRadius: 120,
      radiusMinPixels: 5,
      stroked: true,
      getFillColor: [28, 32, 37, 255],
      getLineColor: [236, 234, 228, 220],
      lineWidthMinPixels: 1.5,
      pickable: true,
    }),
    new TextLayer<Crew>({
      id: "depot-labels",
      data: state.crews,
      getPosition: (c) => [c.lon, c.lat],
      getText: (c) => c.id,
      getSize: 11,
      getColor: [200, 205, 212, 200],
      getPixelOffset: [0, 14],
      fontFamily: "Barlow Semi Condensed, sans-serif",
      fontWeight: 600,
    }),
    new ScatterplotLayer({
      id: "vehicles",
      data: vehicles,
      getPosition: (v: (typeof vehicles)[number]) => v.position,
      getRadius: 60,
      radiusMinPixels: 4,
      stroked: true,
      getFillColor: (v: (typeof vehicles)[number]) => rgb(v.progress >= 1 ? LEVEL_HEX[v.order.level] : "#eceae4", 255),
      getLineColor: (v: (typeof vehicles)[number]) => rgb(v.progress >= 1 ? ATTENTION : "#1c2025", 255),
      lineWidthMinPixels: 1,
      updateTriggers: { getPosition: now, getFillColor: now, getLineColor: now },
    }),
    ...(draft
      ? [
          new ScatterplotLayer({
            id: "draft",
            data: [draft],
            getPosition: (d: { lat: number; lon: number }) => [d.lon, d.lat],
            getRadius: 60,
            radiusMinPixels: 6,
            stroked: true,
            getFillColor: rgb(ATTENTION, 200),
            getLineColor: [28, 32, 37, 255],
            lineWidthMinPixels: 2,
          }),
        ]
      : []),
  ];

  return (
    <div className={`map ${placing ? "map--placing" : ""}`} aria-label="3D map of reports, incidents and crews">
      <DeckGL
        viewState={view}
        onViewStateChange={({ viewState }) => setView(viewState as MapViewState)}
        controller={{ dragRotate: true, touchRotate: true, inertia: 300 }}
        layers={layers}
        getCursor={({ isHovering }) => (placing ? "crosshair" : isHovering ? "pointer" : "grab")}
        onClick={(info) => {
          if (placing && info.coordinate) {
            onPlace(info.coordinate[1], info.coordinate[0]);
            return;
          }
          if (!info.object) onSelect(null);
        }}
        getTooltip={({ object, layer }) => {
          if (!object || !layer) return null;
          if (layer.id === "incidents") {
            const i = object as IncidentView;
            const level = i.assessment?.level ?? "triage";
            return {
              html: `<div class="tt"><b>${CATEGORY_LABEL[i.category]}</b><span>${level}${
                i.assessment ? `, urgency ${Math.round(i.assessment.score)} of 100` : ""
              }</span><span>${i.address || i.borough || ""}</span><span>${i.report_count} report${
                i.report_count === 1 ? "" : "s"
              }</span></div>`,
              style: { background: "transparent", padding: "0" },
            };
          }
          if (layer.id === "depots") {
            const c = object as Crew;
            return {
              html: `<div class="tt"><b>${c.name}</b><span>${c.department}, ${c.depot}</span><span>${c.skills
                .map((s) => CATEGORY_LABEL[s])
                .join(", ")}</span></div>`,
              style: { background: "transparent", padding: "0" },
            };
          }
          return null;
        }}
      >
        <BaseMap
          mapStyle={STYLE}
          attributionControl={{ compact: true }}
          onLoad={(e) => addBuildings(e.target as unknown as MaplibreMap)}
          reuseMaps
        />
      </DeckGL>
      <span className="sr-only">{`${incidents.length} incidents on the map; colours follow the utility marking code: ${Object.keys(CATEGORY_HEX).join(", ")}`}</span>
    </div>
  );
}
