export const pick = (x: number) => convert<string, number>(x);
export const nested = (x: number) => pair<Map<string, number>, boolean>(x);
export const deep = (x: number) => f<G<H<I>>>(x);
export const tagged = (x: number) => tag<string, number>`v`;
export const fnArg = (x: number) => run<(a: number) => string>(x);
export const cmpCall = (x: number) => a < b, c > (d);
export const branchCall = (x: number) => pair<string, number>(x) || x;
export const siblings = [() => a < 1, () => b];
export const inst = (x: number) => a < b, c >
d;
export const handlers = {
  check: (x: string) => new Set<string>([x]).has(x),
};
