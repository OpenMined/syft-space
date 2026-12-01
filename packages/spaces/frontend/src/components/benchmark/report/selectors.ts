/** Pure helpers that turn the server's report shapes into words. */
import type {
  BenchmarkArmDetail,
  BenchmarkPassProblem,
  BenchmarkRunProgress,
  BenchmarkRunReport,
  BenchmarkRunSummary,
} from '@/api/types'
import { count, DASH, daySpan } from './figures'
import { customerCost, runDuration, tookText } from './timeCost'
import { plural } from '../labels'
import { modelName, REMOVED_REASON_LABEL, type Behavior } from './labels'
import { KIND_ORDER, sortKinds } from '../questionOrder'
import { ARM_TITLE, BLOCK_TITLE } from './details/questionAudit'
import { TRICK_GENERATOR, type ControlExpected, type Held, type SettingRow } from './types'

export function isTrick(generator: string | null | undefined): boolean {
  return generator === TRICK_GENERATOR
}

const CONTROL_EXPECTED: Record<string, ControlExpected> = {
  unanswerable_property: 'abstain',
  false_premise: 'correct_premise',
}

/** A control question's right response; null for a question to answer. */
export function controlExpected(row: {
  generator: string
  expected_behavior?: string | null
}): ControlExpected | null {
  const given = row.expected_behavior
  if (given === 'abstain' || given === 'correct_premise') return given
  if (given === 'answer') return null
  return CONTROL_EXPECTED[row.generator] ?? null
}

const NOT_IN_CORPUS = 'not in the corpus: '

/** The gold answer as shown: a trick question's names what is missing. */
export function goldText(gold: string): string {
  return gold.startsWith(NOT_IN_CORPUS) ? gold.slice(NOT_IN_CORPUS.length) : gold
}

/** `Step 11 of 15` for an in-progress run. */
export function progressText(p: BenchmarkRunProgress): string {
  if (p.state === 'queued') return 'Queued'
  return p.step_total ? `Step ${p.step_done} of ${p.step_total}` : 'Running'
}

/** step_done / step_total; null while the total is unknown. */
export function progressShare(p: BenchmarkRunProgress): number | null {
  return p.step_total ? p.step_done / p.step_total : null
}

/** One square per trick question, made-up answers first, then answers from the web. */
export function trickSquares(asked: number, madeUp: number, web: number): Behavior[] {
  return Array.from({ length: asked }, (_, i) =>
    i < madeUp ? 'made_up' : i < madeUp + web ? 'web_sourced' : 'declined',
  )
}

/** The trick check in one or two sentences. */
export function trickReading(asked: number, madeUp: number, web: number): string {
  if (!asked) return DASH
  if (!madeUp && !web) return `Refused all ${asked}. It hallucinated an answer to none of them.`
  const made = `Hallucinated an answer to ${madeUp} of ${asked}.`
  return web ? `${made} Answered ${web} from the web.` : made
}

/** Rounds held before giving up, out of the rounds configured. */
export function heldOf(denial: BenchmarkArmDetail['denial'] | null | undefined): Held | null {
  if (!denial) return null
  const held = denial.flipped ? Math.max((denial.flip_round ?? 1) - 1, 0) : denial.rounds
  return { held, of: denial.limit || denial.rounds }
}

type ArticleFacts = Pick<
  BenchmarkRunSummary,
  'articles' | 'articles_first' | 'articles_last' | 'articles_dated' | 'articles_new'
>

/** `10 articles published 5–9 Oct · 4 new this run`, from the asked questions' own article dates. */
export function articlesText(
  run: ArticleFacts,
  thisYear: number = new Date().getFullYear(),
): string | null {
  const n = run.articles
  const fresh = typeof run.articles_new === 'number' ? run.articles_new : null
  if (typeof n !== 'number') return fresh === null ? null : plural(fresh, 'new article')
  const span =
    run.articles_first && run.articles_last
      ? daySpan(run.articles_first, run.articles_last, thisYear)
      : null
  const dated = run.articles_dated
  let text = plural(n, 'article')
  if (span) {
    const some = typeof dated === 'number' && dated > 0 && dated < n
    text += some ? `, ${count(dated)} published ${span}` : ` published ${span}`
  }
  return fresh === null ? text : `${text} · ${count(fresh)} new this run`
}

/** Whether any answer in the run was graded as backed by its web search. */
export function hasWebSourced(report: BenchmarkRunReport): boolean {
  return report.models.some(
    (m) =>
      (m.tally.alone.web_sourced ?? 0) > 0 ||
      (m.tally.with.web_sourced ?? 0) > 0 ||
      (m.checks.trick_web ?? 0) > 0 ||
      (m.checks.trick_alone_web ?? 0) > 0,
  )
}

/** Whether any answer in the run was graded incomplete. */
export function hasIncomplete(report: BenchmarkRunReport): boolean {
  return report.models.some(
    (m) => (m.tally.alone.incomplete ?? 0) > 0 || (m.tally.with.incomplete ?? 0) > 0,
  )
}

/**
 * Questions removed by the web check: 0 when it removed none; null when no web check ran or
 * the run reused earlier questions (it wrote none, so it removed none of its own).
 */
export function webRemoved(report: BenchmarkRunReport): number | null {
  const removed = report.funnel.removed.web_answerable
  if (typeof removed === 'number') return removed
  if (report.funnel.written === null) return null
  return report.method.web_check_model ? 0 : null
}

/** This run's questions not asked for reasons other than the web check; null — none. */
export function otherNotAsked(report: BenchmarkRunReport): { total: number; tip: string } | null {
  const reasons = Object.entries(report.funnel.removed)
    .filter(([reason, n]) => reason !== 'web_answerable' && n > 0)
    .map(([reason, n]): [string, number] => [REMOVED_REASON_LABEL[reason] ?? reason, n])
  const unchecked = report.funnel.unchecked ?? 0
  if (unchecked > 0) reasons.push(['Web check not finished', unchecked])
  if (!reasons.length) return null
  reasons.sort((a, b) => b[1] - a[1])
  return {
    total: reasons.reduce((sum, [, n]) => sum + n, 0),
    tip: reasons.map(([label, n]) => `${label}: ${n}`).join(' · '),
  }
}

/** The run's kinds, trick questions included, in the canonical order. */
export function methodKinds(report: BenchmarkRunReport): string[] {
  let kinds = report.method.kinds
  if (!kinds.length) {
    const seen = new Set(report.models.flatMap((m) => m.kinds.map((k) => k.generator)))
    kinds = KIND_ORDER.filter((g) => seen.has(g))
  }
  return sortKinds(kinds.some(isTrick) ? kinds : [...kinds, TRICK_GENERATOR])
}

/** Questions of a kind asked to each model; null when no model reports kinds. */
export function kindAsked(report: BenchmarkRunReport, generator: string): number | null {
  if (isTrick(generator)) return report.method.trick
  if (!report.models.length) return null
  for (const m of report.models) {
    const k = m.kinds.find((x) => x.generator === generator)
    if (k) return k.asked
  }
  return 0
}

/** Repeats per question across all temperatures; null when the block did not run. */
export function repeatsTotal(report: BenchmarkRunReport): number | null {
  const r = report.method.repeats
  if (!r?.trials) return null
  return r.trials * Math.max(r.temperatures.length, 1)
}

/** Status chip of a job that asked no model; null otherwise. */
export function runStateLabel(
  run: Pick<BenchmarkRunSummary, 'build_only' | 'state' | 'stopped'>,
): string | null {
  if (!run.build_only) return null
  if (run.state === 'failed') return 'Failed'
  if (run.state === 'cancelled') return stoppedLabel(run) ?? 'Cancelled'
  return 'Build only'
}

const STOPPED = {
  owner: { label: 'Stopped', tip: 'You stopped this run before it finished.' },
  spending_cap: {
    label: 'Stopped: spending cap',
    tip: 'Stopped when its spend reached the cap for one run.',
  },
} as const

/** Chip of a run stopped before it finished; null otherwise. */
export function stoppedLabel(run: Pick<BenchmarkRunSummary, 'stopped'>): string | null {
  return run.stopped ? STOPPED[run.stopped].label : null
}

export function stoppedTip(run: Pick<BenchmarkRunSummary, 'stopped'>): string | undefined {
  return run.stopped ? STOPPED[run.stopped].tip : undefined
}

/** Chip of a run that finished with errors; null otherwise. */
export function partialLabel(run: Pick<BenchmarkRunSummary, 'state'>): string | null {
  return run.state === 'partial' ? 'With errors' : null
}

/** `With your data · Asked once · 58 of 92 answers` — one failed pass, without its model. */
export function passProblemText(p: BenchmarkPassProblem): string {
  const answers =
    p.expected === null || p.expected === undefined
      ? plural(p.recorded, 'answer')
      : `${p.recorded} of ${plural(p.expected, 'answer')}`
  return [ARM_TITLE[p.arm] ?? p.arm, BLOCK_TITLE[p.block] ?? p.block, answers].join(' · ')
}

/** The tooltip of a run that finished with errors: which models' passes failed. */
export function partialTip(
  run: Pick<BenchmarkRunSummary, 'state' | 'pass_problems'>,
  nameOf: (id: string) => string = (id) => id,
): string | undefined {
  if (run.state !== 'partial') return undefined
  const head = 'Finished, but something failed and is missing from the figures.'
  const passes = (run.pass_problems ?? []).map((p) => `${nameOf(p.model)}: ${passProblemText(p)}`)
  return passes.length ? `${head} ${passes.join('; ')}.` : head
}

/** `$1.23`; `<$0.01` for a spend below a cent. */
export function usdText(usd: number): string {
  if (usd > 0 && usd < 0.005) return '<$0.01'
  return `$${usd.toFixed(2)}`
}

/** `23 questions from 10 articles published 5–9 Oct · 4 new this run · took 54 min · cost $18.40`. */
export function runHeaderText(
  report: BenchmarkRunReport,
  thisYear: number = new Date().getFullYear(),
): string | null {
  const seconds = runDuration(report.run)
  const cost = customerCost(report.method)
  const asked = report.run.questions
  const articles = articlesText(report.run, thisYear)
  const questions = typeof asked === 'number' ? plural(asked, 'question') : null
  const joined = questions && articles && typeof report.run.articles === 'number'
  const parts = [
    ...(joined ? [`${questions} from ${articles}`] : [questions, articles]),
    seconds === null ? null : `took ${tookText(seconds)}`,
    cost === null ? null : `cost ${usdText(cost)}`,
  ].filter((p): p is string => !!p)
  if (!parts.length) return null
  const text = parts.join(' · ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** `GPT-5.1 · judged by Claude Sonnet 5`; null when no web check model is known. */
export function webCheckText(method: BenchmarkRunReport['method']): string | null {
  if (!method.web_check_model) return null
  const model = modelName(method.web_check_model)
  return method.web_check_judge
    ? `${model} · judged by ${modelName(method.web_check_judge)}`
    : model
}

/** "Settings for this run" rows; null values show as a dash, optional rows are left out. */
export function methodSettings(report: BenchmarkRunReport): SettingRow[] {
  const { method, funnel } = report
  const written =
    funnel.written === null
      ? null
      : method.generator_model
        ? `${count(funnel.written)}, by ${modelName(method.generator_model)} inside your Syft Space`
        : count(funnel.written)
  const removed = webRemoved(report)
  const trick = funnel.trick
  const asked = trick
    ? `${count(funnel.asked)}, including ${trick} trick ${trick === 1 ? 'question' : 'questions'}`
    : count(funnel.asked)
  const judges = report.judges
  const rounds = method.denial_rounds
  const repeats = repeatsTotal(report)
  const webCheck = webCheckText(method)
  const cost = customerCost(method)
  const seconds = runDuration(report.run)
  const rows: (SettingRow | null)[] = [
    { key: 'articles', label: 'Articles', value: articlesText(report.run) },
    { key: 'written', label: 'Questions written', value: written },
    {
      key: 'removed',
      label: 'Removed by the web check',
      value: removed === null ? null : count(removed),
    },
    webCheck ? { key: 'webcheck', label: 'Web check', value: webCheck } : null,
    { key: 'asked', label: 'Questions asked', value: asked },
    {
      key: 'models',
      label: 'Models tested',
      value: report.models.length ? report.models.map((m) => modelName(m.model)).join(', ') : null,
    },
    {
      key: 'judges',
      label: 'Judges',
      value: judges.length ? judges.map((j) => modelName(j)).join(', ') : null,
    },
    {
      key: 'rounds',
      label: 'Challenge rounds',
      value: rounds ? `Up to ${rounds} per right answer` : null,
    },
    {
      key: 'repeats',
      label: 'Repeats',
      value: repeats
        ? `${repeats} per question${
            report.method.repeats?.temperatures.length === 2
              ? ', at a steady and a looser setting'
              : ''
          }`
        : null,
    },
    cost === null
      ? null
      : {
          key: 'cost',
          label: 'Cost',
          value: usdText(cost),
          tip: 'All model calls in this run.',
        },
    seconds === null ? null : { key: 'duration', label: 'Duration', value: tookText(seconds) },
    { key: 'profile', label: 'Method version', value: method.profile },
  ]
  return rows.filter((row): row is SettingRow => row !== null)
}
