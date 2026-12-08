export function clamp(value: number, low: number, high: number): number {
  if (value < low) {
    return low;
  }
  if (value > high) {
    return high;
  }
  return value;
}

export function label(value: number): string {
  if (value === 0) {
    return "zero";
  }
  return "nonzero";
}
