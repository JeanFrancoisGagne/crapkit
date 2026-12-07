export function statusOf(code: number): string {
  if (code >= 500) {
    return "error";
  }
  if (code >= 400) {
    return "client";
  }
  return "ok";
}

export function routeName(kind: string): string {
  if (kind === "health") {
    return "/health";
  }
  return "/api";
}
