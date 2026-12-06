// An ES TypeScript module file.
export const wrapItem = <T,>(value: T, tag: string): string =>
  tag.length > 0 ? `${tag}:${String(value)}` : String(value);
