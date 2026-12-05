export function branching(x) {
  if (x > 0) {
    return 1;
  }
  return 0;
}

export function straight(x) {
  const y = x + 1;
  return y;
}

export function empty() {}

export const pairA = (x) => x + 1; export const pairB = (x) => x + 2;
