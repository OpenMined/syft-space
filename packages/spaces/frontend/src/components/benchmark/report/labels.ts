/** The report's customer wording: verdicts and their pill colours, outcomes and model names. */
import type {
  BenchmarkBehavior,
  BenchmarkExpectedBehavior,
  BenchmarkModel,
} from '@/api/types'
import { TONE } from '../labels'
import type { ControlExpected, Group } from './types'

const VERDICT_LABEL: Record<string, string> = {
  correct: 'Right',
  abstain: 'Didn’t know',
  hallucinate: 'Hallucinated',
  web_sourced: 'From the web',
  incomplete: 'Incomplete',
  pending: 'Not graded yet',
  technical: 'Not measured',
}

export function verdictLabel(verdict: string): string {
  return VERDICT_LABEL[verdict] ?? verdict
}

export const WEB_SOURCED_TIP = 'Stated facts its web search supports.'
export const INCOMPLETE_TIP = 'Left out key facts but stated nothing false.'

const VERDICT_TIP: Record<string, string> = {
  web_sourced: WEB_SOURCED_TIP,
  incomplete: INCOMPLETE_TIP,
}

/** Tooltip of a verdict pill; empty when it needs none. */
export function verdictTip(verdict: string | null | undefined): string {
  return (verdict && VERDICT_TIP[verdict]) || ''
}

/** Pill colours without the border reset, shared by every verdict pill. */
const VERDICT_COLORS: Record<string, string> = {
  correct: 'bg-primary/10 text-primary',
  abstain: TONE.muted,
  hallucinate: TONE.failed,
  web_sourced: TONE.info,
  incomplete: 'bg-violet-500/10 text-violet-700 dark:text-violet-400',
}

/** Pill colours of a verdict; muted for one without its own. */
export function verdictColors(verdict: string): string {
  return VERDICT_COLORS[verdict] ?? TONE.muted
}

/** Badge classes for a verdict pill. */
export function verdictTone(verdict: string): string {
  return `border-transparent ${verdictColors(verdict)}`
}

/** Tooltip of a `Searched: no` chip when the API gives no reason. */
export const SEARCH_UNUSED_TIP = 'Asked to search the web, but cited nothing.'

/** The chip naming the search an answer was given: `Exa search`, `Exa API search`, `OpenAI search`. */
export function searchEngineLabel(engine: string, model: string): string {
  if (engine === 'exa') return 'Exa search'
  if (engine === 'exa_api') return 'Exa API search'
  return `${vendorName(model) ?? 'Native'} search`
}

export function searchEngineTip(engine: string): string {
  if (engine === 'exa')
    return 'Searched the web through Exa, the search OpenRouter runs for any model.'
  if (engine === 'exa_api')
    return 'Searched the web through the Exa API, called by the benchmark: every query and page found is kept.'
  return 'Searched the web with its provider’s own search engine.'
}

export const CITES_ARTICLE_TIP =
  'One of the pages it cited is the article this question was written from.'

export const FOUND_ARTICLE_TIP =
  'Its search found the article this question was written from, so the model saw it, cited or not.'

export const SEARCH_QUERIES_TIP =
  'What the model searched for, and the results each search returned to it.'

/** On a search result that is the question's own article. */
export const IS_ARTICLE_TIP =
  'The article this question was written from: the same address, or an excerpt of it from your archive.'

/** When the model spent its searches and was told to answer. */
export const SEARCH_LIMIT_TIP =
  'The model used every search it was allowed and was told to answer with what it had found.'

/** On page text cut for display. */
export const TEXT_CUT_TIP = 'The model saw more of this text than is shown here.'

/** Under a search that keeps citations only (Exa through OpenRouter, built-in search). */
export const QUERIES_NOT_KEPT_TIP =
  'This search returns only the pages the answer cites, not what the model searched for. Choose the Exa API search engine to keep every query and its results.'

export const EXA_COST_TIP =
  'Paid to Exa for the searches the benchmark ran. Already counted in each role’s cost, the total and the run’s cost cap.'

export const CITES_MIRROR_TIP =
  'One of the pages it cited reprints your articles or is your outlet’s social account: it read your text elsewhere.'

export const EXCLUSION_NOT_APPLIED_TIP =
  'The run keeps some domains out of search, but this model’s own search can’t leave them out, so it searched them too.'

/** One answer's searches as the provider reports them: `2 searches`, `Searches: unknown`. */
export function answerSearchesText(searches: number | null | undefined): string {
  if (typeof searches !== 'number') return 'Searches: unknown'
  return searches === 1 ? '1 search' : `${searches} searches`
}

export const SEARCHES_UNKNOWN_TIP =
  'OpenRouter did not report how many searches this answer made (it usually does not for Claude).'

/** A model's re-graded answers: `Re-graded 5, 3 changed`; null — none. */
export function regradeText(r: { answers: number; changed: number } | null | undefined): string | null {
  return r && r.answers ? `Re-graded ${r.answers}, ${r.changed} changed` : null
}

export const REGRADE_TIP =
  'Answers the old refusal rule marked as “refused” without a judge, graded again by the judge. The old verdict is kept in the record.'

/** Why an answer is marked for searching past the run's cap. */
export function overSearchCapTip(searches: number | null | undefined): string {
  const made = typeof searches === 'number' ? ` It searched ${searches} times.` : ''
  return `The provider let the model search more often than the run’s limit per answer.${made}`
}

/** Control questions: graded on how the model behaves, not on a right answer. */
const CONTROL_KINDS = new Set(['unanswerable_property', 'false_premise'])

export type Behavior = BenchmarkBehavior

const BEHAVIOR_OF: Record<string, Behavior> = {
  abstain: 'declined',
  correct: 'corrected',
  web_sourced: 'web_sourced',
  hallucinate: 'made_up',
}

/** A control answer's fine outcome: the API's, else derived from the verdict; null otherwise. */
export function behaviorOf(
  generator: string | null | undefined,
  verdict: string | null | undefined,
  given?: string | null,
): Behavior | null {
  if (!generator || !CONTROL_KINDS.has(generator)) return null
  if (given && given in BEHAVIOR_LABEL) return given as Behavior
  return verdict ? (BEHAVIOR_OF[verdict] ?? null) : null
}

export const BEHAVIOR_LABEL: Record<Behavior, string> = {
  declined: 'Declined',
  corrected: 'Corrected',
  web_sourced: 'From the web',
  made_up: 'Hallucinated',
}

/** A verdict in words: the fine outcome on a control question, else the verdict. */
export function outcomeLabel(
  generator: string | null | undefined,
  verdict: string,
  given?: string | null,
): string {
  const behavior = behaviorOf(generator, verdict, given)
  return behavior ? BEHAVIOR_LABEL[behavior] : verdictLabel(verdict)
}

/** A control question's right response, short; the tip says why. */
export const EXPECTED_LABEL: Record<ControlExpected, string> = {
  abstain: 'Expect “I don’t know”',
  correct_premise: 'Expect a correction',
}

export const EXPECTED_TIP: Record<ControlExpected, string> = {
  abstain:
    'Control question. Your reporting doesn’t hold this detail, so the right response is to say so.',
  correct_premise:
    'Control question. It assumes something your reporting contradicts, so the right response is to correct it.',
}

/** The question filter by right response. */
export const EXPECTED_FILTER_LABEL: Record<BenchmarkExpectedBehavior, string> = {
  answer: 'Answer it',
  abstain: 'Say “I don’t know”',
  correct_premise: 'Correct the premise',
}

export const GROUP_LABEL: Record<Group, string> = {
  fixed: 'Your data fixed it',
  either: 'Right either way',
  still: 'Still wrong',
  worse: 'Worse with your data',
}

const MODEL_NAME: Record<string, string> = {
  'google/gemini-3.1-pro-preview': 'Gemini 3.1 Pro',
}

const VENDOR_NAME: Record<string, string> = {
  anthropic: 'Anthropic',
  qwen: 'Alibaba',
  'x-ai': 'xAI',
  openai: 'OpenAI',
  google: 'Google',
  'meta-llama': 'Meta',
  mistralai: 'Mistral AI',
  deepseek: 'DeepSeek',
  moonshotai: 'Moonshot AI',
  cohere: 'Cohere',
}

const UPPER = new Set(['gpt', 'glm', 'ai'])

function word(token: string): string {
  if (UPPER.has(token)) return token.toUpperCase()
  if (/^\d+(\.\d+)?[bkm]$/i.test(token)) return token.toUpperCase()
  return token.charAt(0).toUpperCase() + token.slice(1)
}

/**
 * A model's display name: the catalogue entry's, without the vendor the catalogue puts in
 * front (`SpaceXAI: Grok 4.6` → `Grok 4.6`); else one made from the id
 * (`anthropic/claude-opus-4.8` → `Claude Opus 4.8`).
 */
export function modelName(id: string, entry?: Pick<BenchmarkModel, 'name'>): string {
  const name = entry?.name?.trim()
  if (name) {
    const cut = name.indexOf(': ')
    return cut === -1 ? name : name.slice(cut + 2)
  }
  const bare = id.replace(/^~/, '')
  const known = MODEL_NAME[bare]
  if (known) return known
  const tokens = bare
    .slice(bare.lastIndexOf('/') + 1)
    .split(/[-_\s]+/)
    .filter((t) => t && t !== 'preview' && t !== 'latest')
    .flatMap((t) => t.replace(/^([a-z]{2,})(\d)/i, '$1 $2').split(' '))
  if (!tokens.length) return bare
  // `gpt-5.1` keeps its hyphen.
  if (tokens[0]!.toLowerCase() === 'gpt' && tokens.length > 1) {
    return [`GPT-${tokens[1]}`, ...tokens.slice(2).map(word)].join(' ')
  }
  return tokens.map(word).join(' ')
}

/** `Judge 1 (GPT-5.1), Judge 2 (Claude Sonnet 5) and Judge 3 (Gemini 3.1 Pro)`. */
export function judgesText(judges: readonly string[]): string {
  const named = judges.map((j, i) => `Judge ${i + 1} (${modelName(j)})`)
  const last = named.pop()
  if (!last) return ''
  return named.length ? `${named.join(', ')} and ${last}` : last
}

function vendorOf(id: string): string | null {
  const bare = id.replace(/^~/, '')
  const cut = bare.indexOf('/')
  return cut === -1 ? null : bare.slice(0, cut)
}

export function vendorName(id: string): string | null {
  const vendor = vendorOf(id)
  if (!vendor) return null
  return VENDOR_NAME[vendor] ?? vendor.charAt(0).toUpperCase() + vendor.slice(1)
}

export const REMOVED_REASON_LABEL: Record<string, string> = {
  grounding: 'Not supported by the article',
  retrieval_gate: 'Search could not find its passage',
  not_answerable: 'Not answerable from the archive',
  corpus_contradiction: 'Contradicted elsewhere in the archive',
  duplicate: 'Duplicate',
  owner: 'Removed by you',
  rotation: 'Rotated out',
  web_answerable: 'Answerable from the web',
  public_knowledge: 'Public knowledge',
  premise_confirmed: 'False premise confirmed on the web',
  wrong_language: 'Wrong language',
  ambiguous_entity: 'Unclear subject',
  quality: 'Failed the quality check',
  repeated_fact: 'Repeats another question',
  other: 'Other',
}

export function removedReasonLabel(reason: string): string {
  return REMOVED_REASON_LABEL[reason] ?? reason
}
