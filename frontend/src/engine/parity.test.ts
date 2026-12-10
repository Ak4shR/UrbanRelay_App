import { describe, expect, it } from "vitest";
import fixture from "../../../tests/fixtures/parity.json";
import type { Category } from "../types";
import { classify, hazards, levelFor, ruleScore, severity } from "./rules";

// Same fixture as tests/test_parity.py: the browser engine must follow the Python agents' rules exactly.
describe("parity with the Python agents", () => {
  for (const c of fixture.texts) {
    it(`classifies "${(c.text || c.descriptor).slice(0, 40)}"`, () => {
      const desc = c.descriptor || c.text.slice(0, 80);
      expect(classify(c.complaint_type, desc, c.text)).toEqual({ category: c.category, confidence: c.confidence });
      const hz = hazards(`${desc} ${c.text}`);
      expect(hz).toEqual(c.hazards);
      expect(severity(hz)).toBe(c.severity);
    });
  }
  for (const c of fixture.scores) {
    it(`scores ${c.category} with ${c.hazards.length} hazards`, () => {
      const { score } = ruleScore({ ...(c as object), category: c.category as Category } as Parameters<typeof ruleScore>[0]);
      expect(Math.abs(score - c.score)).toBeLessThanOrEqual(0.11);
      expect(levelFor(score)).toBe(c.level);
    });
  }
});
