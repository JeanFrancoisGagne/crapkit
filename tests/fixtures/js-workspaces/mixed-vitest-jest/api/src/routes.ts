export function statusOf(code: number): string {
  if (code >= 500) {
    return "error";
  }
  return "ok";
}
