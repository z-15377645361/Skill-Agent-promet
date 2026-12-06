import { describe, expect, it } from "vitest";

import {
  deriveBadgesFromSessionState,
  getLatestDatavibeEnvelope,
  parseDatavibeEnvelope,
  stripDatavibeMarkers,
} from "./datavibeFormat.ts";

describe("datavibeFormat vitest coverage", () => {
  it("parses explicit stage, gate, and blocked status markers", () => {
    const parsed = parseDatavibeEnvelope(`
[DATAVIBE_STAGE] Stage 2
[DATAVIBE_GATE] Gate 2
[DATAVIBE_STATUS] waiting_for_confirmation
`);

    expect(parsed.stageLabel).toBe("Stage 2");
    expect(parsed.gateLabel).toBe("Gate 2");
    expect(parsed.status).toBe("waiting_for_confirmation");
    expect(parsed.isBlocked).toBe(true);
    expect(parsed.userActionRequired).toBe("confirm");
  });

  it("derives readable labels from session state identifiers", () => {
    const badges = deriveBadgesFromSessionState({
      stage_id: "stage_outline",
      gate_id: "gate_outline",
      status: "waiting_for_choice",
      blocking_reason: "needs confirmation",
    });

    expect(badges.stageLabel).toBe("outline");
    expect(badges.gateLabel).toBe("outline");
    expect(badges.status).toBe("waiting_for_choice");
    expect(badges.isBlocked).toBe(true);
    expect(badges.blockingReason).toBe("needs confirmation");
  });

  it("finds the latest assistant envelope and strips markers from markdown", () => {
    const parsed = getLatestDatavibeEnvelope([
      { role: "assistant", content: "[DATAVIBE_STAGE] Stage 1" },
      { role: "user", content: "continue" },
      { role: "assistant", content: "Stage 3.5\n\nGate 3.5" },
    ]);
    const cleaned = stripDatavibeMarkers(`
Intro
[DATAVIBE_STAGE] Stage 3
[DATAVIBE_GATE] Gate 3
**Section**
`);

    expect(parsed.stageLabel).toBe("Stage 3.5");
    expect(parsed.gateLabel).toBe("Gate 3.5");
    expect(cleaned).toContain("Intro");
    expect(cleaned).toContain("#### Section");
    expect(cleaned).not.toContain("[DATAVIBE_STAGE]");
  });
});
