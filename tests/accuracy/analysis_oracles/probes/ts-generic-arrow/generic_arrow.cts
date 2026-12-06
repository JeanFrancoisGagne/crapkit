export const pick = (x: number) => convert<string, number>(x);
export const branchCall = (x: number) => pair<string, number>(x) || x;
