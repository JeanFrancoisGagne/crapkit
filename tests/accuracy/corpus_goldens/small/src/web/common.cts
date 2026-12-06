// A CommonJS TypeScript module file.
function formatEntry(key: string, value: string | undefined): string {
  return `${key}=${value ?? "none"}`;
}

export = { formatEntry };
