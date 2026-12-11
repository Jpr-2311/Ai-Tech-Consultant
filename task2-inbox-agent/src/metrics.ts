/** Numbers that show whether the agent is getting better: computed from reviews, never typed in. */
import type { Store } from "./store.ts";

export interface VersionMetrics {
  playbookVersion: number;
  reviewed: number;
  uneditedRate: number;
  editedRate: number;
  rejectedRate: number;
  /** Mean word-level change between the draft and what the human sent (0 = sent as written). Rejections excluded. */
  meanEditRatio: number | null;
}

export function metricsByPlaybook(store: Store): VersionMetrics[] {
  const groups = new Map<number, { outcomes: string[]; ratios: number[] }>();
  for (const rv of store.allReviews()) {
    const d = store.getDraft(rv.draftId);
    if (!d) continue;
    const g = groups.get(d.playbookVersion) ?? { outcomes: [], ratios: [] };
    g.outcomes.push(rv.outcome);
    if (rv.outcome !== "rejected") g.ratios.push(rv.editRatio);
    groups.set(d.playbookVersion, g);
  }
  const r3 = (x: number) => Math.round(x * 1000) / 1000;
  return [...groups.entries()].sort((a, b) => a[0] - b[0]).map(([playbookVersion, g]) => {
    const n = g.outcomes.length;
    const rate = (o: string) => r3(g.outcomes.filter((x) => x === o).length / n);
    return { playbookVersion, reviewed: n, uneditedRate: rate("unedited"), editedRate: rate("edited"), rejectedRate: rate("rejected"),
      meanEditRatio: g.ratios.length ? r3(g.ratios.reduce((a, b) => a + b, 0) / g.ratios.length) : null };
  });
}
