// A CommonJS module in TypeScript (.cts). Hand ccn, NIST SP 500-235 sec. 4.1:
// label 3 (two case labels, the default excluded; ccn_mod 2); pick, a typed
// generic arrow, 2 (??).
function label(n: number): string {
  switch (n) {
    case 0:
      return "zero";
    case 1:
      return "one";
    default:
      return "many";
  }
}

const pick = <T,>(a: T | undefined, b: T): T => a ?? b;

export = { label, pick };
