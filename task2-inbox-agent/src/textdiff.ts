/** How different are two texts? Used to decide "unedited" and to measure draft quality. */

const normalize = (s: string) => s.replace(/\s+/g, " ").trim();
const words = (s: string) => normalize(s).split(" ").filter(Boolean);

/** True when a human changed nothing but whitespace. This is what "without changing" means in the 20-draft rule. */
export function isUnedited(draft: string, final: string): boolean {
  return normalize(draft) === normalize(final);
}

/** Word-level Levenshtein distance divided by the longer text: 0 = identical, 1 = completely different. */
export function editRatio(a: string, b: string): number {
  const x = words(a);
  const y = words(b);
  if (x.length === 0 && y.length === 0) return 0;
  let prev = Array.from({ length: y.length + 1 }, (_, j) => j);
  for (let i = 1; i <= x.length; i++) {
    const cur: number[] = [i];
    for (let j = 1; j <= y.length; j++) {
      const cost = x[i - 1] === y[j - 1] ? 0 : 1;
      cur[j] = Math.min((prev[j] ?? 0) + 1, (cur[j - 1] ?? 0) + 1, (prev[j - 1] ?? 0) + cost);
    }
    prev = cur;
  }
  return (prev[y.length] ?? 0) / Math.max(x.length, y.length);
}
