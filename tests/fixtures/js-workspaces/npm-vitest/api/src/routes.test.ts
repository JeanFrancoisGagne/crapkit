import { describe, expect, it } from "vitest";
import { routeName, statusOf } from "./routes";

describe("routes", () => {
  it("classifies ok and error status codes", () => {
    expect(statusOf(200)).toBe("ok");
    expect(statusOf(503)).toBe("error");
  });

  it("maps route names", () => {
    expect(routeName("health")).toBe("/health");
    expect(routeName("items")).toBe("/api");
  });
});
