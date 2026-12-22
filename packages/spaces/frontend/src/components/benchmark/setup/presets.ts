/**
 * Presets: setup values to start a run's settings from. Built-in ones set only
 * the size of a run, its judges and its checks (off); a saved one holds every setting the page
 * shows, models and judges included.
 *
 * Kept free of Vue so every rule here is testable on its own.
 */
import type { BenchmarkPreset } from '@/api/types'
import type { SectionId, SetupForm } from './setupForm'

/** The page's fields a preset carries: all but the endpoint's own. */
export type PresetField = Exclude<keyof SetupForm, 'enabled' | 'collection' | 'preset'>

export type PresetValues = Partial<Pick<SetupForm, PresetField>>

/** The section each field is shown in, for telling which sections differ from the preset. */
export const FIELD_SECTION: Record<PresetField, SectionId> = {
  windowDays: 'articles',
  datasetMode: 'articles',
  generateInCycle: 'articles',
  excludedSections: 'articles',
  excludedMaterialTypes: 'articles',

  writer: 'questions',
  writeAtMost: 'questions',
  disabledKinds: 'questions',
  pairsPerChunk: 'questions',
  minChunkChars: 'questions',
  perArticle: 'questions',
  perThousandChars: 'questions',
  minPerArticle: 'questions',
  answerCoverage: 'questions',
  entityCheck: 'questions',
  qualityCheck: 'questions',

  webCheckModel: 'webcheck',
  webCheckJudge: 'webcheck',
  keepAtMost: 'webcheck',
  manualPriority: 'webcheck',
  webCheckPanel: 'webcheck',
  webDisagreement: 'webcheck',

  models: 'models',
  retrievalTopK: 'models',
  contextDocs: 'models',
  fragmentMaxChars: 'models',
  similarityThreshold: 'models',
  answerMaxTokens: 'models',

  judges: 'grading',
  judgeCount: 'grading',
  judgePolicy: 'grading',
  keyFacts: 'grading',
  textMetrics: 'grading',
  judgeTemperature: 'grading',
  judgeReasoning: 'grading',

  webAlone: 'search',
  webWithData: 'search',
  webWriter: 'search',
  webJudges: 'search',
  webEngine: 'search',
  webMaxResults: 'search',
  webMaxSearches: 'search',
  webCheckSearches: 'search',
  webExcludedDomains: 'search',
  webMirrorDomains: 'search',

  challenge: 'checks',
  denialRounds: 'checks',
  repeat: 'checks',
  repeatSettings: 'checks',
  repeatTrials: 'checks',
  consistencyFloor: 'checks',
  reuseAnswers: 'checks',

  maxFailures: 'limits',
  maxJobUsd: 'limits',
  modelConcurrency: 'limits',
  endpointConcurrency: 'limits',
  schedule: 'limits',
  scheduleAt: 'limits',
  combinePeriods: 'limits',
}

const PRESET_FIELDS = Object.keys(FIELD_SECTION) as PresetField[]

/** A preset as the page offers it. */
export interface PresetOption {
  /** A built-in key, or a saved preset's id. */
  key: string
  name: string
  description: string
  values: PresetValues
  builtIn: boolean
}

export const BUILT_IN_PRESETS: PresetOption[] = [
  {
    key: 'quick',
    name: 'Quick check',
    description: 'Up to 100 questions from the last day, 50 kept, one judge.',
    values: {
      windowDays: 1,
      writeAtMost: 100,
      keepAtMost: 50,
      disabledKinds: [],
      judgeCount: 1,
      challenge: false,
      repeat: false,
      schedule: '',
      maxJobUsd: 10,
    },
    builtIn: true,
  },
  {
    key: 'daily',
    name: 'Daily monitoring',
    description: 'Up to 200 questions from the last day, 100 kept.',
    values: {
      windowDays: 1,
      writeAtMost: 200,
      keepAtMost: 100,
      disabledKinds: [],
      challenge: false,
      repeat: false,
      schedule: '',
      maxJobUsd: 100,
    },
    builtIn: true,
  },
  {
    key: 'full',
    name: 'Full evaluation',
    description: 'Every article so far, up to 1,000 questions, 500 kept, three judges.',
    values: {
      windowDays: 0,
      writeAtMost: 1000,
      keepAtMost: 500,
      disabledKinds: [],
      judgeCount: 3,
      challenge: false,
      repeat: false,
      schedule: '',
      maxJobUsd: 300,
    },
    builtIn: true,
  },
]

function copy<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T
}

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b)
}

/** Whether a stored value can stand in the field: same kind as the page's own. */
function fits(current: unknown, value: unknown): boolean {
  if (Array.isArray(current)) return Array.isArray(value)
  // NaN (a model's own default) is stored as null.
  if (typeof current === 'number') return typeof value === 'number' || value === null
  return typeof value === typeof current
}

/** The values a saved preset keeps: every field the page shows. */
export function presetValuesOf(form: SetupForm): PresetValues {
  const values: Record<string, unknown> = {}
  for (const field of PRESET_FIELDS) values[field] = copy(form[field])
  return values as PresetValues
}

/** The known fields of stored values that fit the page; the rest is left out. */
export function knownValues(form: SetupForm, stored: Record<string, unknown>): PresetValues {
  const values: Record<string, unknown> = {}
  for (const field of PRESET_FIELDS) {
    if (field in stored && fits(form[field], stored[field])) {
      values[field] = stored[field] === null ? NaN : stored[field]
    }
  }
  return values as PresetValues
}

/** The form with the preset's values over it, and the preset named as its start. */
export function applyPreset(form: SetupForm, preset: PresetOption): SetupForm {
  // Copied before reading: a copy would turn NaN back into null.
  return { ...form, ...knownValues(form, copy(preset.values)), preset: preset.key }
}

/** Fields whose values differ from the preset's; a built-in one sets only some. */
export function changedFields(form: SetupForm, preset: PresetOption): PresetField[] {
  const values = knownValues(form, preset.values)
  return (Object.keys(values) as PresetField[]).filter((field) => !same(form[field], values[field]))
}

/** Sections holding a value that differs from the preset. */
export function changedSections(form: SetupForm, preset: PresetOption | null): Set<SectionId> {
  if (!preset) return new Set()
  return new Set(changedFields(form, preset).map((field) => FIELD_SECTION[field]))
}

/** Built-in presets first, then the saved ones by name. */
export function presetOptions(saved: BenchmarkPreset[]): PresetOption[] {
  return [
    ...BUILT_IN_PRESETS,
    ...saved.map((p) => ({
      key: p.id,
      name: p.name,
      description: p.description,
      values: p.values as PresetValues,
      builtIn: false,
    })),
  ]
}
