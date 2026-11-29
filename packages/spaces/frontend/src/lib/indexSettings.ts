/**
 * The settings of a ChromaDB-backed dataset type, in two groups the backend
 * schema marks with `section`:
 * - `index` (embedding model, chunking, HNSW build parameters): chosen at
 *   creation; an edit is saved as pending and applies with a re-ingest;
 * - `search` (HNSW ef_search, hybrid search): applies to the next query.
 * The backend owns the model list and every bound.
 */
import type { ConfigSchemaProperty, EmbeddingModelChoice, LegacyChunking } from '@/api/types'

export const MODEL_KEY = 'embeddingModel'
export const CHUNK_SIZE_KEY = 'chunkSize'
export const OVERLAP_KEY = 'chunkOverlap'
export const HYBRID_KEY = 'hybridMode'

export interface IndexNumberField {
  name: string
  label: string
  description: string
  min?: number
  max?: number
  advanced: boolean
  // false for a decimal field.
  integer: boolean
}

export interface HybridField {
  name: string
  label: string
  description: string
  choices: string[]
  // Models whose index can hold sparse weights.
  sparseModels: string[]
}

export const HYBRID_LABELS: Record<string, string> = {
  off: 'Off',
  bm25: 'BM25 (word match)',
  sparse: 'Sparse (bge-m3 weights)',
}

export interface IndexSchema {
  models: EmbeddingModelChoice[]
  // What create sends when the owner picks nothing.
  createDefault: string
  // What a stored configuration without a model was embedded with, and how
  // it is chunked: the original chunker, not the model's tokenizer.
  unsetMeans: string
  unsetChunking: LegacyChunking | null
  modelDescription: string
  numbers: IndexNumberField[]
}

/** Field values as the form holds them: strings, '' meaning "default". */
export type IndexDraft = Record<string, string>

const numericBound = (prop: ConfigSchemaProperty, key: 'minimum' | 'maximum') => {
  if (typeof prop[key] === 'number') return prop[key]
  for (const branch of prop.anyOf ?? []) {
    const value = branch[key]
    if (typeof value === 'number') return value
  }
  return undefined
}

const schemaType = (prop: ConfigSchemaProperty): string | undefined => {
  if (prop.type) return prop.type
  return prop.anyOf?.find((b) => b.type && b.type !== 'null')?.type as string | undefined
}

const numberField = (name: string, prop: ConfigSchemaProperty): IndexNumberField => ({
  name,
  label: prop.title ?? name,
  description: prop.description ?? '',
  min: numericBound(prop, 'minimum'),
  max: numericBound(prop, 'maximum'),
  advanced: prop.advanced === true,
  integer: schemaType(prop) !== 'number',
})

const sectionEntries = (
  properties: Record<string, ConfigSchemaProperty> | undefined,
  section: 'index' | 'search',
) => Object.entries(properties ?? {}).filter(([, p]) => p.section === section)

/** The index section of a type's schema, or null when the type has none. */
export const indexSchema = (
  properties: Record<string, ConfigSchemaProperty> | undefined,
): IndexSchema | null => {
  const entries = sectionEntries(properties, 'index')
  const model = entries.find(([name]) => name === MODEL_KEY)?.[1]
  if (!model?.models?.length) return null
  const fallback = model.models[0]!.value
  return {
    models: model.models,
    createDefault: model.createDefault ?? fallback,
    unsetMeans: model.unsetMeans ?? model.createDefault ?? fallback,
    unsetChunking: model.unsetChunking ?? null,
    modelDescription: model.description ?? '',
    numbers: entries
      .filter(([name]) => name !== MODEL_KEY)
      .map(([name, prop]) => numberField(name, prop)),
  }
}

/** The numeric fields of a type's search section; empty when the type has none. */
export const searchFields = (
  properties: Record<string, ConfigSchemaProperty> | undefined,
): IndexNumberField[] =>
  sectionEntries(properties, 'search')
    .filter(([, prop]) => !Array.isArray(prop.enum))
    .map(([name, prop]) => numberField(name, prop))

/** The hybrid search mode of a type's search section, or null without one. */
export const hybridField = (
  properties: Record<string, ConfigSchemaProperty> | undefined,
): HybridField | null => {
  const prop = sectionEntries(properties, 'search').find(([name]) => name === HYBRID_KEY)?.[1]
  if (!prop || !Array.isArray(prop.enum)) return null
  return {
    name: HYBRID_KEY,
    label: prop.title ?? HYBRID_KEY,
    description: prop.description ?? '',
    choices: prop.enum.map(String),
    sparseModels: prop.sparseModels ?? [],
  }
}

/** Keys of the index section, for pages that list the rest generically. */
export const indexKeys = (properties: Record<string, ConfigSchemaProperty> | undefined) =>
  new Set(sectionEntries(properties, 'index').map(([name]) => name))

/** Keys of the index and search sections. */
export const settingKeys = (properties: Record<string, ConfigSchemaProperty> | undefined) =>
  new Set([...indexKeys(properties), ...sectionEntries(properties, 'search').map(([name]) => name)])

export const modelChoice = (schema: IndexSchema, value: string): EmbeddingModelChoice | undefined =>
  schema.models.find((m) => m.value === value)

export const initialIndexDraft = (schema: IndexSchema): IndexDraft => ({
  [MODEL_KEY]: schema.createDefault,
  ...Object.fromEntries(schema.numbers.map((f) => [f.name, ''])),
})

const parsed = (raw: string | undefined, integer = true): number | null => {
  const text = (raw ?? '').trim()
  if (text === '') return null
  const n = Number(text)
  if (!Number.isFinite(n)) return NaN
  return integer && !Number.isInteger(n) ? NaN : n
}

/** The chunk size the draft amounts to: the typed one, else the model's default. */
export const draftChunkSize = (schema: IndexSchema, draft: IndexDraft): number | null => {
  const typed = parsed(draft[CHUNK_SIZE_KEY])
  if (typed !== null) return typed
  return modelChoice(schema, draft[MODEL_KEY] ?? '')?.defaultChunkSize ?? null
}

/** Range messages for numeric fields keyed by field; blanks are fine. */
export const numberErrors = (
  fields: IndexNumberField[],
  draft: IndexDraft,
): Record<string, string> => {
  const errors: Record<string, string> = {}
  for (const field of fields) {
    const n = parsed(draft[field.name], field.integer)
    if (n === null) continue
    if (Number.isNaN(n)) errors[field.name] = field.integer ? 'Whole number' : 'A number'
    else if (field.min !== undefined && n < field.min) errors[field.name] = `At least ${field.min}`
    else if (field.max !== undefined && n > field.max) errors[field.name] = `At most ${field.max}`
  }
  return errors
}

/** Validation messages keyed by field; empty when the draft can be sent. */
export const indexDraftErrors = (
  schema: IndexSchema,
  draft: IndexDraft,
): Record<string, string> => {
  const errors = numberErrors(schema.numbers, draft)
  const model = modelChoice(schema, draft[MODEL_KEY] ?? '')
  if (!model) errors[MODEL_KEY] = 'Choose a model'
  const size = parsed(draft[CHUNK_SIZE_KEY])
  if (model && size !== null && !errors[CHUNK_SIZE_KEY] && size > model.maxChunkSize) {
    errors[CHUNK_SIZE_KEY] = `At most ${model.maxChunkSize} for this model`
  }
  const overlap = parsed(draft[OVERLAP_KEY])
  const chunk = draftChunkSize(schema, draft)
  if (
    overlap !== null &&
    chunk !== null &&
    !errors[OVERLAP_KEY] &&
    !Number.isNaN(chunk) &&
    overlap > Math.floor(chunk / 2)
  ) {
    errors[OVERLAP_KEY] = `At most ${Math.floor(chunk / 2)} (half the chunk)`
  }
  return errors
}

/** The configuration keys create sends; blanks are left to the backend's defaults. */
export const indexConfiguration = (
  schema: IndexSchema,
  draft: IndexDraft,
): Record<string, unknown> => {
  const config: Record<string, unknown> = { [MODEL_KEY]: draft[MODEL_KEY] || schema.createDefault }
  for (const field of schema.numbers) {
    const n = parsed(draft[field.name])
    if (n !== null && !Number.isNaN(n)) config[field.name] = n
  }
  return config
}

export interface IndexSettingRow {
  key: string
  label: string
  value: string
  hint?: string
}

const shortModelName = (name: string) => name.split('/').pop() ?? name

/**
 * What a stored dataset is indexed with, one row per setting. A dataset from
 * before the settings resolves the way the backend resolves it: the legacy
 * model, the original chunking, Chroma's HNSW defaults.
 */
export const resolvedIndexSettings = (
  schema: IndexSchema,
  configuration: Record<string, unknown>,
): IndexSettingRow[] => {
  const stored = configuration[MODEL_KEY]
  const legacy = stored === undefined || stored === null ? schema.unsetChunking : null
  const modelName = String(stored ?? schema.unsetMeans)
  const model = modelChoice(schema, modelName)
  const rows: IndexSettingRow[] = [
    {
      key: MODEL_KEY,
      label: 'Embedding model',
      value: model ? `${model.label} · ${model.dimension}d` : modelName,
    },
  ]
  for (const field of schema.numbers) {
    const value = configuration[field.name]
    if (value !== undefined && value !== null) {
      rows.push({ key: field.name, label: field.label, value: String(value) })
    } else if (field.name === CHUNK_SIZE_KEY && legacy) {
      const tokenizer = shortModelName(legacy.tokenizer)
      rows.push({
        key: field.name,
        label: field.label,
        value: `${legacy.chunkSize} (${tokenizer} tokenizer)`,
        hint: `Created before per-dataset settings: chunked as Space always did, in ${tokenizer} tokens, so new items match the chunks already indexed.`,
      })
    } else if (field.name === CHUNK_SIZE_KEY) {
      rows.push({
        key: field.name,
        label: field.label,
        value: String(model?.defaultChunkSize ?? ''),
      })
    } else if (field.name === OVERLAP_KEY) {
      rows.push({ key: field.name, label: field.label, value: String(legacy?.chunkOverlap ?? 0) })
    } else {
      rows.push({ key: field.name, label: field.label, value: 'Default' })
    }
  }
  return rows
}

/** A draft of numeric fields holding the stored values, blanks where none. */
export const numberDraftFromStored = (
  fields: IndexNumberField[],
  configuration: Record<string, unknown>,
): IndexDraft =>
  Object.fromEntries(
    fields.map((f) => {
      const value = configuration[f.name]
      return [f.name, value === undefined || value === null ? '' : String(value)]
    }),
  )

/** The draft an index edit starts from: what is stored, a model for a legacy row. */
export const indexDraftFromStored = (
  schema: IndexSchema,
  configuration: Record<string, unknown>,
): IndexDraft => ({
  [MODEL_KEY]: String(configuration[MODEL_KEY] ?? schema.unsetMeans),
  ...numberDraftFromStored(schema.numbers, configuration),
})

/** The keys whose draft moved from where the edit started; a blank sends null. */
export const draftPatch = (
  names: string[],
  start: IndexDraft,
  draft: IndexDraft,
): Record<string, unknown> => {
  const patch: Record<string, unknown> = {}
  for (const name of names) {
    const before = (start[name] ?? '').trim()
    const after = (draft[name] ?? '').trim()
    if (before === after) continue
    patch[name] = name === MODEL_KEY || name === HYBRID_KEY ? after : parsed(after, false)
  }
  return patch
}

/** What a re-ingest would build with: the applied settings under the pending ones. */
export const desiredConfiguration = (
  configuration: Record<string, unknown>,
  pending: Record<string, unknown> | null | undefined,
): Record<string, unknown> => ({ ...configuration, ...pending })

/** The edit that drops pending settings: every index key back to its applied value. */
export const discardPendingPatch = (
  schema: IndexSchema,
  configuration: Record<string, unknown>,
): Record<string, unknown> =>
  Object.fromEntries(
    [MODEL_KEY, ...schema.numbers.map((f) => f.name)].map((name) => [
      name,
      configuration[name] ?? null,
    ]),
  )

/** The pending value of each index row that differs from the applied one. */
export const pendingIndexValues = (
  schema: IndexSchema,
  configuration: Record<string, unknown>,
  pending: Record<string, unknown> | null | undefined,
): Record<string, string> => {
  if (!pending) return {}
  const applied = new Map(resolvedIndexSettings(schema, configuration).map((r) => [r.key, r.value]))
  return Object.fromEntries(
    resolvedIndexSettings(schema, desiredConfiguration(configuration, pending))
      .filter((row) => row.value !== applied.get(row.key))
      .map((row) => [row.key, row.value]),
  )
}

/** One row per search setting: the stored value, or Default. */
export const searchSettingRows = (
  fields: IndexNumberField[],
  configuration: Record<string, unknown>,
): IndexSettingRow[] =>
  fields.map((field) => {
    const value = configuration[field.name]
    return {
      key: field.name,
      label: field.label,
      value: value === undefined || value === null ? 'Default' : String(value),
      hint: field.description,
    }
  })

/** The hybrid search row: the stored mode, Off when unset. */
export const hybridSettingRow = (
  field: HybridField,
  configuration: Record<string, unknown>,
): IndexSettingRow => {
  const value = String(configuration[field.name] ?? 'off')
  return {
    key: field.name,
    label: field.label,
    value: HYBRID_LABELS[value] ?? value,
    hint: field.description,
  }
}
