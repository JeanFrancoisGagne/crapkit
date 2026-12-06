export type CondCheckFn<T> = T extends (
  a: number
) => infer U
  ? U
  : never;

export type CondBranchFn<T> = T extends string
  ? (a: T) => void
  : never;

export type MakeInstance<T> = new (
  a: number,
) => T;

export function condFnReturn<Foo>(x: Foo): Foo extends (a: number) => infer U ? U : never {
  return x as never;
}

export class CondMethodImpl<F, R, X, A extends unknown[], O> {
  implement(f: F): R extends X
    ? (...a: A) => R
    : O {
    return f as never;
  }
}
