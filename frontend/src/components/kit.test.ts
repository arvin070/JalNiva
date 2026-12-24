import { describe, expect, it } from "vitest";
import { fmt, inr, toneFor } from "./kit";

describe("status tones", () => {
  it("maps workflow states to accessible tones", () => {
    expect(toneFor("decision_verified")).toBe("good");
    expect(toneFor("concept_reviewed")).toBe("good");
    expect(toneFor("rejected")).toBe("critical");
    expect(toneFor("high_hazard_identified")).toBe("critical");
    expect(toneFor("objection")).toBe("serious");
    expect(toneFor("further_investigation_required")).toBe("serious");
    expect(toneFor("draft")).toBe("warn");
    expect(toneFor("no_official_decision_on_record")).toBe("neutral");
    expect(toneFor(undefined)).toBe("neutral");
    expect(toneFor("not_verified")).toBe("warn");
    expect(toneFor("unverified")).toBe("warn");
    expect(toneFor("not_suitable")).toBe("critical");
  });
});

describe("number formatting", () => {
  it("uses Indian grouping and marks missing values", () => {
    expect(inr(1234567)).toBe("₹ 12,34,567");
    expect(fmt(null)).toBe("—");
    expect(fmt(1.234, 2)).toBe("1.23");
  });
});
