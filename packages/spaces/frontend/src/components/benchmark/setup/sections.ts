/**
 * The setup page's sections as the menu on the right shows them: title, a
 * one-line summary of what is set, and the problems each holds.
 *
 * Kept free of Vue so every rule here is testable on its own.
 */
import { plural } from '../labels'
import {
  SCHEDULES,
  SEARCH_ENGINES,
  enabledKindCount,
  parseDomainList,
  parseNumberList,
} from './setupForm'
import type { Problem, SectionId, SetupForm } from './setupForm'

export interface SectionDef {
  id: SectionId
  title: string
  /** The pipeline's step number; none for the overview and the whole-run sections. */
  step?: number
  /** A group heading shown above the section in the menu. */
  group?: string
}

export const SECTIONS: SectionDef[] = [
  { id: 'overview', title: 'Overview' },
  { id: 'articles', title: 'Your articles', step: 1, group: 'Pipeline' },
  { id: 'questions', title: 'Write questions', step: 2 },
  { id: 'webcheck', title: 'Web check', step: 3 },
  { id: 'models', title: 'Ask the models', step: 4 },
  { id: 'grading', title: 'Grade the answers', step: 5 },
  { id: 'search', title: 'Web search', group: 'Whole run' },
  { id: 'checks', title: 'Reliability checks' },
  { id: 'limits', title: 'Limits and schedule' },
]

export function sectionTitle(id: SectionId): string {
  return SECTIONS.find((s) => s.id === id)?.title ?? id
}

export function isSectionId(value: unknown): value is SectionId {
  return SECTIONS.some((s) => s.id === value)
}

/** What a summary needs beyond the form. */
export interface SummaryContext {
  kinds: string[]
  /** Articles in the time window; null while unknown. */
  articles: number | null
  nameOf: (id: string) => string
  /** The preset's name, with "changed" when the page differs from it; '' — none. */
  presetLine: string
  /** Model names a summary spells out before "+N". */
  maxNames?: number
  /** Models by family only (GPT, Opus, Gemini), for the narrow menu. */
  short?: boolean
}

/** Families named by their own word, the vendor's prefix dropped. */
const FAMILIES: [RegExp, string][] = [
  [/\bopus\b/, 'Opus'],
  [/\bsonnet\b/, 'Sonnet'],
  [/\bhaiku\b/, 'Haiku'],
  [/\bfable\b/, 'Fable'],
  [/\bgpt\b/, 'GPT'],
  [/\bo\d\b/, 'OpenAI o'],
  [/\bgemini\b/, 'Gemini'],
  [/\bgemma\b/, 'Gemma'],
  [/\bmistral\b|\bmagistral\b/, 'Mistral'],
  [/\bgrok\b/, 'Grok'],
  [/\bllama\b/, 'Llama'],
  [/\bdeepseek\b/, 'DeepSeek'],
  [/\bqwen\d*\b/, 'Qwen'],
  [/\bkimi\b/, 'Kimi'],
]

/** "openai/gpt-5.5" -> "GPT", "anthropic/claude-opus-5-5" -> "Opus"; unknown — the full name. */
export function familyName(id: string, nameOf: (id: string) => string): string {
  const model = (id.split('/').pop() ?? id).toLowerCase().replace(/[-_.:]/g, ' ')
  return FAMILIES.find(([pattern]) => pattern.test(model))?.[1] ?? nameOf(id)
}

/**
 * "Opus, GPT +2": the first names, then how many more. Short names that would
 * repeat (two GPT models) keep their full names.
 */
export function namesList(
  ids: string[],
  nameOf: (id: string) => string,
  max = 2,
  short = false,
): string {
  const families = ids.map((id) => familyName(id, nameOf))
  const names = ids.map((id, at) =>
    short && families.filter((f) => f === families[at]).length === 1 ? families[at] : nameOf(id),
  )
  const limit = Math.max(1, max)
  const more = ids.length - limit
  const shown = names.slice(0, limit).join(', ')
  return more > 0 ? `${shown} +${more}` : shown
}

function labelOf(choices: { value: string; label: string }[], value: string): string {
  return choices.find((c) => c.value === value)?.label ?? value
}

function count(n: number): string {
  return n.toLocaleString('en-US')
}

/** One line per section: what is set there, shortest first. */
export function sectionSummary(id: SectionId, form: SetupForm, ctx: SummaryContext): string {
  const parts: string[] = []
  const one = (model: string) => (ctx.short ? familyName(model, ctx.nameOf) : ctx.nameOf(model))
  switch (id) {
    case 'overview':
      return ctx.presetLine || 'No preset'
    case 'articles': {
      parts.push(form.windowDays > 0 ? `Last ${plural(form.windowDays, 'day')}` : 'Every article')
      if (ctx.articles !== null) parts.push(plural(ctx.articles, 'article'))
      const skipped =
        parseDomainList(form.excludedSections).length + form.excludedMaterialTypes.length
      if (skipped) parts.push(`${skipped} skipped`)
      break
    }
    case 'questions':
      parts.push(`Up to ${count(form.writeAtMost)}`)
      parts.push(plural(enabledKindCount(form, ctx.kinds), 'kind'))
      parts.push(form.writer ? one(form.writer) : 'no writer')
      break
    case 'webcheck':
      parts.push(form.webCheckModel ? one(form.webCheckModel) : 'No model')
      parts.push(form.keepAtMost > 0 ? `keep ${count(form.keepAtMost)}` : 'keep all')
      break
    case 'models':
      parts.push(
        form.models.length
          ? namesList(form.models, ctx.nameOf, ctx.maxNames, ctx.short)
          : 'No models',
      )
      parts.push(plural(form.contextDocs, 'excerpt'))
      break
    case 'grading': {
      const judges = form.judges.slice(0, form.judgeCount)
      parts.push(plural(form.judgeCount, 'judge'))
      if (judges[0]) parts.push(`${one(judges[0])} counts`)
      break
    }
    case 'search': {
      parts.push(labelOf(SEARCH_ENGINES, form.webEngine))
      const domains = parseDomainList(`${form.webExcludedDomains} ${form.webMirrorDomains}`).length
      if (domains) parts.push(`${plural(domains, 'site')} left out`)
      break
    }
    case 'checks': {
      const trials = parseNumberList(form.repeatSettings)?.length ?? 0
      parts.push(
        form.challenge ? `Challenge ${plural(form.denialRounds, 'round')}` : 'Challenge off',
      )
      parts.push(form.repeat ? `repeats ${trials} × ${form.repeatTrials}` : 'repeats off')
      break
    }
    case 'limits':
      parts.push(form.maxJobUsd > 0 ? `$${count(form.maxJobUsd)} cap` : 'No spending cap')
      parts.push(
        form.schedule === '24h' && form.scheduleAt
          ? `every day at ${form.scheduleAt} UTC`
          : labelOf(SCHEDULES, form.schedule).toLowerCase(),
      )
      break
  }
  return parts.join(' · ')
}

/** Problems grouped by the section they are fixed in. */
export function problemsBySection(problems: Problem[]): Map<SectionId, string[]> {
  const out = new Map<SectionId, string[]>()
  for (const p of problems) out.set(p.section, [...(out.get(p.section) ?? []), p.text])
  return out
}
