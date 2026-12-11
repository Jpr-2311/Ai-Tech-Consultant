/**
 * A small assertion helper with the familiar expect(...).toBe(...) style, built on Node's
 * own test runner and assert module, so the project needs no test framework to install.
 */
import assert from "node:assert/strict";
export { describe, it, afterEach } from "node:test";

type Json = unknown;
const isObj = (v: Json): v is Record<string, Json> => typeof v === "object" && v !== null;
const show = (v: Json) => { try { return JSON.stringify(v); } catch { return String(v); } };

class Matcher {
  readonly test: (actual: Json) => boolean;
  readonly label: string;
  constructor(test: (actual: Json) => boolean, label: string) { this.test = test; this.label = label; }
}
const asymmetric = (m: Json): m is Matcher => m instanceof Matcher;

/** Deep equality like vitest's toEqual: ignores prototypes and undefined-valued keys. */
function equals(a: Json, b: Json): boolean {
  if (asymmetric(b)) return b.test(a);
  if (Object.is(a, b)) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((x, i) => equals(x, b[i]));
  if (isObj(a) && isObj(b) && !Array.isArray(a) && !Array.isArray(b)) {
    const ka = Object.keys(a).filter((k) => a[k] !== undefined);
    const kb = Object.keys(b).filter((k) => b[k] !== undefined);
    return ka.length === kb.length && ka.every((k) => equals(a[k], b[k]));
  }
  return false;
}
/** Is `expected` contained in `actual`? (objects: every expected key matches; arrays: same length, element-wise) */
function contains(actual: Json, expected: Json): boolean {
  if (asymmetric(expected)) return expected.test(actual);
  if (Array.isArray(expected)) return Array.isArray(actual) && actual.length === expected.length && expected.every((x, i) => contains(actual[i], x));
  if (isObj(expected)) return isObj(actual) && Object.keys(expected).every((k) => contains(actual[k], expected[k]));
  return Object.is(actual, expected);
}

function throwsCheck(err: unknown, expected: unknown): void {
  assert.ok(err !== undefined, "expected it to throw, but it did not");
  const message = err instanceof Error ? err.message : String(err);
  if (expected instanceof RegExp) assert.match(message, expected);
  else if (typeof expected === "string") assert.ok(message.includes(expected), `expected error message to include "${expected}", got "${message}"`);
  else if (typeof expected === "function") assert.ok(err instanceof (expected as new (...a: never[]) => Error), `expected error of type ${(expected as { name: string }).name}, got ${err instanceof Error ? err.name : typeof err}: ${message}`);
}

function matchers(actual: Json, negate: boolean, label?: string) {
  const check = (ok: boolean, what: string) => {
    const pass = negate ? !ok : ok;
    if (!pass) assert.fail(`${label ? label + ": " : ""}expected ${show(actual)} ${negate ? "not " : ""}${what}`);
  };
  return {
    toBe: (e: Json) => check(Object.is(actual, e), `to be ${show(e)}`),
    toEqual: (e: Json) => check(equals(actual, e), `to equal ${show(e)}`),
    toMatchObject: (e: Json) => check(contains(actual, e), `to match object ${show(e)}`),
    toHaveLength: (n: number) => check((actual as { length?: number })?.length === n, `to have length ${n} (got ${(actual as { length?: number })?.length})`),
    toContain: (x: Json) => check(typeof actual === "string" ? actual.includes(String(x)) : Array.isArray(actual) && actual.some((y) => equals(y, x)), `to contain ${show(x)}`),
    toMatch: (re: RegExp | string) => check(typeof actual === "string" && (re instanceof RegExp ? re.test(actual) : actual.includes(re)), `to match ${String(re)}`),
    toBeNull: () => check(actual === null, "to be null"),
    toBeUndefined: () => check(actual === undefined, "to be undefined"),
    toBeTruthy: () => check(Boolean(actual), "to be truthy"),
    toBeGreaterThan: (n: number) => check((actual as number) > n, `to be greater than ${n}`),
    toBeGreaterThanOrEqual: (n: number) => check((actual as number) >= n, `to be at least ${n}`),
    toBeLessThan: (n: number) => check((actual as number) < n, `to be less than ${n}`),
    toThrow: (expected?: RegExp | string | (new (...a: never[]) => Error)) => {
      let thrown: unknown;
      try { (actual as () => unknown)(); } catch (e) { thrown = e ?? new Error("threw undefined"); }
      if (negate) { assert.ok(thrown === undefined, "expected it not to throw"); return; }
      throwsCheck(thrown, expected);
    },
  };
}

export function expect(actual: Json, label?: string) {
  return {
    ...matchers(actual, false, label),
    not: matchers(actual, true, label),
    rejects: {
      toThrow: async (expected?: RegExp | string | (new (...a: never[]) => Error)) => {
        let thrown: unknown;
        try { await (actual as Promise<unknown>); } catch (e) { thrown = e ?? new Error("rejected with undefined"); }
        throwsCheck(thrown, expected);
      },
    },
  };
}
expect.arrayContaining = (items: Json[]) => new Matcher((a) => Array.isArray(a) && items.every((i) => a.some((x) => equals(x, i))), `arrayContaining(${show(items)})`);
