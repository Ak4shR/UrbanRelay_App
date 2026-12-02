import type { Category, Level } from "../types";

/**
 * Fault colours follow the APWA uniform colour code that crews spray on streets before digging:
 * red = electric, blue = potable water, green = sewer/drain, white = proposed excavation,
 * pink = survey marks, purple = irrigation (used here for street trees).
 */
export const CATEGORY_HEX: Record<Category, string> = {
  street_light: "#ff6b57",
  traffic_signal: "#e5322d",
  water_main_hydrant: "#3d7dff",
  sewer_drainage: "#22b35e",
  pothole_road: "#eceae4",
  sidewalk_curb: "#f47bb5",
  tree_hazard: "#a77bff",
  other: "#9aa3ad",
};

export const CATEGORY_LABEL: Record<Category, string> = {
  pothole_road: "Road surface",
  street_light: "Street lighting",
  traffic_signal: "Traffic signal",
  sidewalk_curb: "Sidewalk and curb",
  water_main_hydrant: "Water main and hydrant",
  sewer_drainage: "Sewer and drainage",
  tree_hazard: "Street tree",
  other: "Other",
};

export const MARKING_NOTE: Record<Category, string> = {
  street_light: "red: electric",
  traffic_signal: "red: electric",
  water_main_hydrant: "blue: potable water",
  sewer_drainage: "green: sewer",
  pothole_road: "white: excavation",
  sidewalk_curb: "pink: survey",
  tree_hazard: "purple: irrigation",
  other: "grey",
};

/** Road-marking yellow is reserved for what needs attention: P1 and anything awaiting a human. */
export const ATTENTION = "#f2c230";

export const LEVEL_HEX: Record<Level, string> = {
  P1: ATTENTION,
  P2: "#e8935a",
  P3: "#8fa3b8",
  P4: "#5d6976",
};

export const LEVEL_TEXT: Record<Level, string> = {
  P1: "Within 4 hours",
  P2: "Within 24 hours",
  P3: "Within 3 days",
  P4: "Scheduled",
};

export function rgb(hex: string, alpha = 255): [number, number, number, number] {
  const h = hex.replace("#", "");
  return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16), alpha];
}

export function categoryRgb(c: Category | undefined, alpha = 255) {
  return rgb(CATEGORY_HEX[c ?? "other"] ?? CATEGORY_HEX.other, alpha);
}
