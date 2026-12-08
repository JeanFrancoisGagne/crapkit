import { describe, expect, it } from "vitest";
import { clamp, label } from "./calc";

describe("calc", () => {
  it("clamps below low and passes middle", () => {
    expect(clamp(-1, 0, 10)).toBe(0);
    expect(clamp(5, 0, 10)).toBe(5);
  });

  it("labels zero and nonzero", () => {
    expect(label(0)).toBe("zero");
    expect(label(3)).toBe("nonzero");
  });
});
