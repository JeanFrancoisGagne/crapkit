// TypeScript decision and regular expression probes for crapkit.

type Callback = () => number;
type BoxGetter = () => { x: number } | undefined;

export function nullishFallback(a: number | null, b: number) {
  return a ?? b;
}

export function nullishAssign(a: number | null, b: number) {
  a ??= b;
  return a;
}

export function optProp(a: { x: number } | undefined) {
  return a?.x;
}

export function optCall(g: Callback | undefined) {
  return g?.();
}

export function optElem(a: number[] | undefined, k: number) {
  return a?.[k];
}

export function optChain(a: { b?: { c: number } } | undefined) {
  return a?.b?.c;
}

export function optAfterCall(g: BoxGetter) {
  return g()?.x;
}

export function optAfterIndex(a: Array<{ x: number } | undefined>) {
  return a[0]?.x;
}

export function regexLookahead(s: string) {
  return /(?=a)b/.test(s);
}

export function regexNamed(s: string) {
  return /(?<y>\d+)/.exec(s);
}

export function regexNoncap(s: string) {
  return /(?:a)b/.test(s);
}

export function regexNegLookahead(s: string) {
  return /(?!a)b/.test(s);
}

export function regexLookbehind(s: string) {
  return /(?<=a)b/.test(s);
}

export function regexNegLookbehind(s: string) {
  return /(?<!a)b/.test(s);
}

export function regexQuantifier(s: string) {
  return /a?b/.test(s);
}
