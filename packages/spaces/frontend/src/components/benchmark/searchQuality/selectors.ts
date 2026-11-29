/**
 * What the Search quality pages compute from a comparison: the headline view, the best variant
 * and the conclusion line (the same rule as the benchmark's .docx report), the recall curve
 * from the question matrix, the by-kind grid and the cell labels.
 */
import type {
  Comparison,
  ComparisonJob,
  ComparisonMatrix,
  ComparisonTargetFigures,
  Interval,
  MatrixCell,
  RetrievalView,
} from '@/api/types/searchQuality'
import { kindLabel } from '../kinds'
import { DASH, pct } from '../report/figures'

/** Paired comparisons and the headline are at this k. */
export const K = 5

/** The masking kinds: the answer is the missing span itself. */
export const FILL_IN_KINDS = ['named_entity_masking', 'numeric_masking', 'temporal_masking']

export const VIEW_NOUN: Record<RetrievalView, string> = { answer: 'answers', article: 'articles' }

/** One colour per endpoint, the current one first; the .docx report draws the same. */
export const SERIES = ['#4c6ef5', '#2f9e44', '#f08c00', '#9c36b5', '#1098ad', '#e03131']

export function seriesColor(index: number): string {
  return SERIES[index % SERIES.length]!
}

export function isFillIn(kind: string): boolean {
  return FILL_IN_KINDS.includes(kind)
}

export function isActive(job: ComparisonJob | null | undefined): boolean {
  return job?.state === 'queued' || job?.state === 'running'
}

/** `120 ms`; a dash when unknown. */
export function ms(x: number | null | undefined): string {
  return typeof x === 'number' ? `${Math.round(x).toLocaleString('en')} ms` : DASH
}

/** `72% (64–79%)`. */
export function pctWithCi(value: number | null | undefined, ci?: Interval | null): string {
  if (typeof value !== 'number') return DASH
  return ci ? `${pct(value)} (${pct(ci.low)}–${pct(ci.high)})` : pct(value)
}

/** `0.61 (0.52–0.70)`. */
export function mrrWithCi(value: number | null | undefined, ci?: Interval | null): string {
  if (typeof value !== 'number') return DASH
  const f = (x: number) => x.toFixed(2)
  return ci ? `${f(value)} (${f(ci.low)}–${f(ci.high)})` : f(value)
}

export function recallAt(
  t: ComparisonTargetFigures,
  view: RetrievalView,
  k: number = K,
): number | null {
  const value = t.found?.[`by_${view}`]?.recall?.[String(k)]
  return typeof value === 'number' ? value : null
}

/** `answer` when any endpoint measured a question by answer, else `article`. */
export function headlineView(targets: ComparisonTargetFigures[]): RetrievalView {
  return targets.some((t) => (t.found?.by_answer?.measured ?? 0) > 0) ? 'answer' : 'article'
}

/**
 * The best variant: the highest Recall@5, then the higher MRR, then the lower median latency;
 * null with fewer than two measured variants.
 */
export function bestIndex(targets: ComparisonTargetFigures[], view: RetrievalView): number | null {
  const scored = targets
    .map((t, index) => ({ t, index, recall: recallAt(t, view) }))
    .filter((x): x is { t: ComparisonTargetFigures; index: number; recall: number } => {
      return x.recall !== null
    })
  if (scored.length < 2) return null
  const key = (x: (typeof scored)[number]) =>
    [
      x.recall,
      x.t.found[`by_${view}`].mrr ?? -1,
      -(x.t.latency_ms.p50 ?? Number.POSITIVE_INFINITY),
    ] as const
  let best = scored[0]!
  for (const x of scored.slice(1)) {
    const a = key(x)
    const b = key(best)
    if (a[0] > b[0] || (a[0] === b[0] && (a[1] > b[1] || (a[1] === b[1] && a[2] > b[2])))) {
      best = x
    }
  }
  return best.index
}

export function targetName(t: { title?: string; target: string }): string {
  return t.title || t.target
}

/** The report's first line: the best variant against the current one, and its search time. */
export function conclusionText(targets: ComparisonTargetFigures[]): string {
  const view = headlineView(targets)
  const noun = VIEW_NOUN[view]
  const measured = targets.filter((t) => recallAt(t, view) !== null)
  if (!measured.length) return 'No question was measured.'
  if (measured.length === 1) {
    const t = measured[0]!
    return `${targetName(t)} finds ${pct(recallAt(t, view))} of ${noun} in the top 5, at ${ms(t.latency_ms.p50)} median.`
  }
  const best = targets[bestIndex(targets, view) ?? 0]!
  const base = targets[0]!
  const found = `${pct(recallAt(best, view))} of ${noun} in the top 5 at ${ms(best.latency_ms.p50)} median`
  if (best === base) return `The current search, ${targetName(best)}, is the best: ${found}.`
  const baseRecall = recallAt(base, view)
  if (baseRecall === null) {
    return `${targetName(best)} is the best: ${found}. The current ${targetName(base)} was not measured.`
  }
  const gain = Math.round(((recallAt(best, view) ?? 0) - baseRecall) * 100)
  let text =
    `${targetName(best)} finds ${gain} points more ${noun} in the top 5 than the current ` +
    `${targetName(base)} (${pct(recallAt(best, view))} vs ${pct(baseRecall)}), at ` +
    `${ms(best.latency_ms.p50)} median vs ${ms(base.latency_ms.p50)}.`
  const diff = best.vs_baseline?.[view]?.difference
  if (diff && diff.low <= 0 && diff.high >= 0) text += ' The difference is within the noise.'
  return text
}

/** Recall@k for k = 1 … depth per endpoint, from the matrix's first ranks. */
export function recallCurves(
  matrix: ComparisonMatrix,
  view: RetrievalView,
): Record<string, (number | null)[]> {
  const out: Record<string, (number | null)[]> = {}
  for (const key of matrix.targets) {
    const firsts: (number | null)[] = []
    for (const item of matrix.items) {
      const cell = item.targets[key]
      if (!cell || item.control || cell.status !== 'measured') continue
      if (view === 'answer' && !item.has_passage) continue
      firsts.push(view === 'answer' ? cell.first_answer : cell.first_article)
    }
    out[key] = Array.from({ length: matrix.depth }, (_, i) =>
      firsts.length ? firsts.filter((r) => r !== null && r <= i + 1).length / firsts.length : null,
    )
  }
  return out
}

export interface KindRow {
  kind: string
  label: string
  fillIn: boolean
  cells: { value: number | null; measured: number }[]
}

/** Kinds × endpoints at Recall@5; fill-ins first. */
export function kindRows(targets: ComparisonTargetFigures[], view: RetrievalView): KindRow[] {
  const kinds = new Set<string>()
  for (const t of targets) for (const kind of Object.keys(t.found?.by_kind ?? {})) kinds.add(kind)
  return [...kinds]
    .map((kind) => ({
      kind,
      label: kindLabel(kind),
      fillIn: isFillIn(kind),
      cells: targets.map((t) => {
        const figures = t.found.by_kind?.[kind]?.[`by_${view}`]
        const value = figures?.recall?.[String(K)]
        return { value: typeof value === 'number' ? value : null, measured: figures?.measured ?? 0 }
      }),
    }))
    .filter((row) => row.cells.some((c) => c.measured > 0))
    .sort((a, b) => Number(b.fillIn) - Number(a.fillIn) || a.label.localeCompare(b.label))
}

/** Heat tone of a share: the stronger, the more saturated. */
export function heat(value: number | null): string {
  if (value === null) return 'transparent'
  return `color-mix(in oklab, var(--color-primary) ${Math.round(8 + value * 62)}%, transparent)`
}

const STATUS_TEXT: Record<string, { text: string; tip: string }> = {
  search_error: { text: 'error', tip: 'The search failed; not counted as a miss.' },
  article_missing: { text: 'no article', tip: 'The article is not in this dataset; left out.' },
  article_changed: { text: 'changed', tip: 'The article changed since the test set; left out.' },
  control: { text: 'control', tip: 'A trick question; never in the figures.' },
}

/** One cell of the questions × endpoints matrix: the rank, a miss or why it was left out. */
export function cellLabel(
  cell: MatrixCell | null | undefined,
  view: RetrievalView,
  hasPassage: boolean,
): { text: string; tone: 'hit' | 'miss' | 'muted'; tip: string | null } {
  if (!cell) return { text: DASH, tone: 'muted', tip: 'Not searched.' }
  const status = STATUS_TEXT[cell.status]
  if (status) return { text: status.text, tone: 'muted', tip: cell.error || status.tip }
  if (view === 'answer' && !hasPassage) {
    return { text: DASH, tone: 'muted', tip: 'No answer passage to look for.' }
  }
  const rank = view === 'answer' ? cell.first_answer : cell.first_article
  if (rank === null) return { text: 'miss', tone: 'miss', tip: null }
  return { text: `#${rank}`, tone: rank <= K ? 'hit' : 'miss', tip: null }
}

/** `Searching kb-e5 (2 of 3) · 40 of 120 questions`. */
export function progressText(job: ComparisonJob | null | undefined): string {
  if (!job) return ''
  if (job.state === 'queued') return 'Waiting to start'
  const parts: string[] = []
  if (job.model) {
    const of = job.total ? ` (${Math.min(job.done + 1, job.total)} of ${job.total})` : ''
    parts.push(`Searching ${job.model}${of}`)
  }
  if (job.step_total) parts.push(`${job.step_done} of ${job.step_total} questions`)
  return parts.join(' · ') || 'Starting'
}

/** The share done, counting the endpoint in progress; null when unknown. */
export function progressShare(job: ComparisonJob | null | undefined): number | null {
  if (!job || !job.total) return null
  const within = job.step_total ? job.step_done / job.step_total : 0
  return Math.min(1, (job.done + within) / job.total)
}

const STATE_LABEL: Record<string, string> = {
  queued: 'Queued',
  running: 'Running',
  succeeded: 'Done',
  partial: 'With errors',
  failed: 'Failed',
  cancelled: 'Stopped',
}

export function stateLabel(state: string | undefined): string {
  return (state && STATE_LABEL[state]) || state || DASH
}

/** `+8 pts (+2 to +14)`. */
export function differenceText(diff: Interval | null | undefined): string {
  if (!diff) return DASH
  const p = (x: number) => {
    const n = Math.round(x * 100)
    return n > 0 ? `+${n}` : n < 0 ? `−${-n}` : '0'
  }
  return `${p(diff.estimate)} pts (${p(diff.low)} to ${p(diff.high)})`
}

/** The thresholds an endpoint is set up with, and what each would cut. */
export function thresholdNotes(t: ComparisonTargetFigures, view: RetrievalView): string[] {
  return (t.thresholds ?? []).map((th) => {
    const sources = th.sources
      .map((s) => (s === 'benchmark' ? 'benchmark runs' : 'Space default'))
      .join(', ')
    return `Cut-off ${th.value} (${sources}) would drop ${th.cut?.[view] ?? 0} of the ${VIEW_NOUN[view]} found.`
  })
}

/** The list's best Recall@5: by answer, or by article when none was measured by answer. */
export function bestRecall(c: Comparison): string {
  const lines = (c.headline ?? []).map((h) => h['recall@5'])
  const answers = lines.map((l) => l.answer).filter((x): x is number => typeof x === 'number')
  const articles = lines.map((l) => l.article).filter((x): x is number => typeof x === 'number')
  const pick = answers.length ? answers : articles
  return pick.length ? `${pct(Math.max(...pick))}${answers.length ? '' : ' by article'}` : DASH
}

/** The endpoints a comparison measured, in order: name and key. */
export function comparisonTargets(c: Comparison): { key: string; name: string }[] {
  return c.targets.map((t) => ({ key: t.target, name: targetName(t) }))
}
