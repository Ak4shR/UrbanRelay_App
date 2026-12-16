/**
 * Browser port of the agents' deterministic rules (urbanrelay/agents/*.py).
 * Kept in step with Python by tests/fixtures/parity.json, which both test suites check.
 */
import type { Category, Level } from "../types";

export const CATEGORY_DEPARTMENT: Record<Category, string> = {
  pothole_road: "DOT",
  street_light: "DOT",
  traffic_signal: "DOT",
  sidewalk_curb: "DOT",
  water_main_hydrant: "DEP",
  sewer_drainage: "DEP",
  tree_hazard: "DPR",
  other: "DOT",
};

const COMPLAINT_CATEGORY: Record<string, Category> = {
  "street condition": "pothole_road",
  "highway condition": "pothole_road",
  "street light condition": "street_light",
  "traffic signal condition": "traffic_signal",
  "sidewalk condition": "sidewalk_curb",
  "curb condition": "sidewalk_curb",
  "water system": "water_main_hydrant",
  sewer: "sewer_drainage",
  "damaged tree": "tree_hazard",
  "overgrown tree/branches": "tree_hazard",
  "dead/dying tree": "tree_hazard",
};

const KEYWORD_CATEGORY: [RegExp, Category][] = [
  [/pot ?hole|cave[- ]?in|sinkhole|road surface|asphalt|pavement|street condition/, "pothole_road"],
  [/street ?lights?|street ?lamps?|lamp ?post|lamppost|light out/, "street_light"],
  [/traffic (signal|light)|signal (out|dark)|pedestrian signal|ped signal|controller/, "traffic_signal"],
  [/sidewalk|curb|kerb|trip hazard/, "sidewalk_curb"],
  [/hydrant|water main|main break|broken main|burst main|water leak|no water|gushing|leak/, "water_main_hydrant"],
  [/sewer|catch basin|manhole|drain|flood|backup/, "sewer_drainage"],
  [/\btrees?\b|\bbranch(es)?\b|\blimbs?\b/, "tree_hazard"],
];

const HAZARD_PATTERNS: [RegExp, string][] = [
  [/cave[- ]?in|sink ?hole|collapse/, "cave_in"],
  [/wire[s]? exposed|exposed wire|live wire|wires? down|sparking/, "exposed_wiring"],
  [/manhole (cover )?(missing|open)|missing manhole|open manhole/, "open_manhole"],
  [/water main|main break|broken main|burst main|gushing|geyser/, "water_main_break"],
  [/signal (out|dark)|all (lights|signals) out|traffic lights? (is |are )?(out|dark|off|not working)|signal not working/, "signal_outage"],
  [/flood|backing up|sewer backup|backup/, "flooding"],
  [/hydrant running|hydrant (leaking|open)/, "hydrant_running"],
  [/trees? (is |are )?(down|fell|fallen|uprooted)|fallen (tree|branch|limb)|hanging (limb|branch)|(branch|limb|tree)e?s? (has |have )?(fallen|come down)/, "fallen_tree"],
  [/blocking|blocked (lane|road|street)|road closed/, "road_blocked"],
  [/emergency/, "declared_emergency"],
  [/lamppost (damaged|knocked)|pole (down|leaning)|knocked down/, "damaged_pole"],
];

export const SEVERE_HAZARDS = new Set(["cave_in", "exposed_wiring", "open_manhole", "water_main_break", "signal_outage", "fallen_tree"]);
export const SENSITIVE_SITES = new Set(["school", "kindergarten", "hospital", "clinic", "nursing_home"]);
const PRECEDENT_OUTCOMES = new Set(["repaired", "not_found", "duplicate", "referred"]);

export const CATEGORY_BASE: Record<Category, number> = {
  water_main_hydrant: 42,
  traffic_signal: 40,
  sewer_drainage: 34,
  tree_hazard: 32,
  pothole_road: 30,
  street_light: 24,
  sidewalk_curb: 20,
  other: 18,
};

export function classify(complaintType: string, descriptor: string, text: string): { category: Category; confidence: number } {
  const ct = complaintType.toLowerCase().trim();
  if (COMPLAINT_CATEGORY[ct]) return { category: COMPLAINT_CATEGORY[ct], confidence: 0.95 };
  const t = `${complaintType} ${descriptor} ${text}`.toLowerCase();
  for (const [re, cat] of KEYWORD_CATEGORY) if (re.test(t)) return { category: cat, confidence: 0.7 };
  return { category: "other", confidence: 0.4 };
}

const FILLER = new Set("hi hello hey there test testing ok okay thanks thank you please yes no lol is are anyone someone just here you this my me it".split(" "));

/** False for greetings, tests and symbols. Unfamiliar wording still counts as a description. */
export function describesSomething(text: string): boolean {
  return (text.toLowerCase().match(/\p{L}{2,}/gu) ?? []).some((w) => !FILLER.has(w));
}

export function hazards(text: string): string[] {
  const t = text.toLowerCase();
  return HAZARD_PATTERNS.filter(([re]) => re.test(t)).map(([, flag]) => flag);
}

export function severity(hz: string[]): number {
  if (hz.some((h) => SEVERE_HAZARDS.has(h))) return hz.length > 1 ? 5 : 4;
  return hz.length ? 3 : 2;
}

export function levelFor(score: number): Level {
  if (score >= 80) return "P1";
  if (score >= 60) return "P2";
  if (score >= 35) return "P3";
  return "P4";
}

export const LEVEL_FLOOR: Record<Level, number> = { P1: 80, P2: 60, P3: 35, P4: 0 };
export const LEVEL_ORDER: Record<Level, number> = { P1: 1, P2: 2, P3: 3, P4: 4 };

export interface ScoreInput {
  category: Category;
  hazards: string[];
  report_count: number;
  critical_sites?: { name: string; kind: string; distance_m: number }[];
  weather?: { freeze_thaw?: boolean; precip_24h_mm?: number | null } | null;
  repeat_requests?: number;
  similar_outcomes?: (string | null)[];
}

const human = (s: string) => s.replace(/_/g, " ");

export function ruleScore(inc: ScoreInput, withContext = true): { score: number; factors: string[] } {
  let score = CATEGORY_BASE[inc.category] ?? 18;
  const factors = [`base ${human(inc.category)} risk`];
  const severe = inc.hazards.filter((h) => SEVERE_HAZARDS.has(h));
  const other = inc.hazards.filter((h) => !SEVERE_HAZARDS.has(h));
  if (severe.length) {
    score += 20 + 6 * (severe.length - 1);
    factors.push("hazard: " + severe.map(human).join(", "));
  }
  if (other.length) {
    score += 6 * other.length;
    factors.push("aggravating: " + other.map(human).join(", "));
  }
  if (inc.report_count > 1) {
    score += Math.min(16, 7 * Math.log2(inc.report_count));
    factors.push(`${inc.report_count} independent reports`);
  }
  if (withContext) {
    const near = (inc.critical_sites ?? []).filter((s) => SENSITIVE_SITES.has(s.kind) && s.distance_m <= 150);
    if (near.length) {
      score += 8;
      factors.push(`near ${human(near[0].kind)} (${near[0].name})`);
    }
    const w = inc.weather ?? {};
    if (w.freeze_thaw && ["pothole_road", "water_main_hydrant", "sidewalk_curb"].includes(inc.category)) {
      score += 6;
      factors.push("freeze-thaw weather");
    }
    if ((w.precip_24h_mm ?? 0) >= 10 && ["sewer_drainage", "tree_hazard"].includes(inc.category)) {
      score += 8;
      factors.push("heavy rain");
    }
    const rep = inc.repeat_requests ?? 0;
    if (rep >= 2) {
      score += Math.min(10, 3 * rep);
      factors.push(`repeat location (${rep} prior requests)`);
    }
    const known = (inc.similar_outcomes ?? []).filter((o): o is string => !!o && PRECEDENT_OUTCOMES.has(o));
    if (known.length >= 2) {
      const real = known.filter((o) => o === "repaired").length / known.length;
      if (real <= 0.34) {
        score -= 12;
        factors.push(`precedent: only ${Math.round(real * 100)}% of similar past requests were real faults`);
      } else if (real >= 0.66) {
        score += 8;
        factors.push(`precedent: ${Math.round(real * 100)}% of similar past requests needed a repair`);
      }
    }
  }
  return { score: Math.max(0, Math.min(100, Math.round(score * 10) / 10)), factors };
}

const INSTRUCTIONS: Record<Category, string> = {
  pothole_road: "Set up lane protection, cut and fill the defect (hot-mix if available, cold-patch otherwise), compact and photograph before/after.",
  street_light: "Isolate the circuit, check lamp, photocell and fuse; replace faulty part; confirm illumination at dusk test.",
  traffic_signal: "Put intersection on flash or deploy police/temporary stop control if dark; diagnose controller and heads; restore timing plan.",
  sidewalk_curb: "Cone and tape the trip hazard, grind or temporary-patch; log for permanent slab replacement if needed.",
  water_main_hydrant: "Locate and close the controlling valve, notify affected customers, assess for main break vs. hydrant leak, repair and flush.",
  sewer_drainage: "Clear the catch basin/sewer with jet truck, check for collapse with CCTV if recurrent, secure any open manhole immediately.",
  tree_hazard: "Secure the area, remove hanging or fallen limbs, assess remaining tree for structural failure, clear the carriageway.",
  other: "Inspect, make safe and report findings for follow-up.",
};
const SAFETY_PREFIX: Record<string, string> = {
  exposed_wiring: "LIVE ELECTRICAL HAZARD - treat wires as energised, keep public 10 m back. ",
  open_manhole: "OPEN MANHOLE - cover or barricade on arrival before anything else. ",
  cave_in: "CAVE-IN - close the lane/road, check for undermined utilities before entering. ",
  water_main_break: "MAIN BREAK - check for road undermining and nearby basements. ",
  signal_outage: "DARK SIGNAL - request traffic control at the intersection. ",
  fallen_tree: "FALLEN TREE - check for entangled wires before cutting. ",
};

export function instructionsFor(category: Category, hz: string[]): string {
  return (hz.map((h) => SAFETY_PREFIX[h] ?? "").join("") + INSTRUCTIONS[category]).slice(0, 700);
}

/** Minutes of on-site work per category (mirrors store.JOB_MINUTES). */
export const JOB_MINUTES: Record<Category, number> = {
  pothole_road: 60,
  street_light: 45,
  traffic_signal: 75,
  sidewalk_curb: 90,
  water_main_hydrant: 150,
  sewer_drainage: 120,
  tree_hazard: 120,
  other: 60,
};
