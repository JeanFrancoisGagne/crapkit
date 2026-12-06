export const pick = (x: number) => convert<string, number>(x);
export const view = (x: number) => <div>{x}</div>;
export const ident = <T,>(x: T) => x;
