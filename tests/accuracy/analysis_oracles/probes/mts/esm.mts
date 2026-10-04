// An ES module in TypeScript (.mts). Hand ccn, NIST SP 500-235 sec. 4.1:
// clamp 3 (two ifs); first, a typed generic arrow, 2 (a conditional operator).
export function clamp(v: number, lo: number, hi: number): number {
  if (v < lo) {
    return lo;
  }
  if (v > hi) {
    return hi;
  }
  return v;
}

export const first = <T,>(xs: T[]): T | undefined =>
  xs.length > 0 ? xs[0] : undefined;
