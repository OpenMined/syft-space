import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import IndexSettingsDialog from '@/components/IndexSettingsDialog.vue'
import SearchSettingsDialog from '@/components/SearchSettingsDialog.vue'
import type { ConfigSchemaProperty } from '@/api/types'
import { editableFields } from '@/lib/datasetConfig'
import {
  discardPendingPatch,
  draftPatch,
  indexDraftFromStored,
  indexSchema,
  pendingIndexValues,
  searchFields,
  searchSettingRows,
  settingKeys,
  type IndexSchema,
} from '@/lib/indexSettings'

const api = vi.hoisted(() => ({ update: vi.fn() }))
vi.mock('@/api/endpoints/datasets', () => ({ datasetsApi: api }))

const E5 = 'intfloat/multilingual-e5-large'
const MINILM = 'sentence-transformers/all-MiniLM-L6-v2'

const properties: Record<string, ConfigSchemaProperty> = {
  collectionName: { type: 'string', axis: 'vector_store' },
  embeddingModel: {
    title: 'Embedding model',
    anyOf: [{ type: 'string', enum: [MINILM, E5] }, { type: 'null' }],
    axis: 'vector_store',
    editable: true,
    section: 'index',
    unsetMeans: E5,
    unsetChunking: { tokenizer: MINILM, chunkSize: 256, chunkOverlap: 0 },
    createDefault: E5,
    models: [
      {
        value: MINILM,
        label: 'all-MiniLM-L6-v2 (English)',
        dimension: 384,
        maxChunkSize: 254,
        defaultChunkSize: 254,
      },
      {
        value: E5,
        label: 'multilingual-e5-large',
        dimension: 1024,
        maxChunkSize: 508,
        defaultChunkSize: 256,
      },
    ],
  },
  chunkSize: {
    title: 'Chunk size',
    anyOf: [{ type: 'integer', minimum: 16 }, { type: 'null' }],
    axis: 'vector_store',
    editable: true,
    section: 'index',
  },
  chunkOverlap: {
    title: 'Overlap',
    type: 'integer',
    minimum: 0,
    axis: 'vector_store',
    editable: true,
    section: 'index',
  },
  hnswSearchEf: {
    title: 'HNSW search ef',
    description: 'Candidates examined per query',
    anyOf: [{ type: 'integer', minimum: 1, maximum: 10000 }, { type: 'null' }],
    axis: 'vector_store',
    editable: true,
    section: 'search',
  },
}

const schema = (): IndexSchema => indexSchema(properties)!
const APPLIED = { collectionName: 'c', embeddingModel: E5, chunkSize: 256, chunkOverlap: 0 }

describe('settings groups', () => {
  it('reads the search section apart from the index', () => {
    expect(searchFields(properties).map((f) => [f.name, f.min, f.max])).toEqual([
      ['hnswSearchEf', 1, 10000],
    ])
    expect(schema().numbers.map((f) => f.name)).toEqual(['chunkSize', 'chunkOverlap'])
    expect([...settingKeys(properties)]).toEqual([
      'embeddingModel',
      'chunkSize',
      'chunkOverlap',
      'hnswSearchEf',
    ])
  })

  it('keeps sectioned fields out of the generic editor', () => {
    expect(editableFields({ properties })).toEqual([])
  })

  it('shows an unset search setting as Default', () => {
    expect(searchSettingRows(searchFields(properties), {}).map((r) => r.value)).toEqual(['Default'])
    expect(
      searchSettingRows(searchFields(properties), { hnswSearchEf: 200 }).map((r) => r.value),
    ).toEqual(['200'])
  })
})

describe('index edit helpers', () => {
  it('starts from the stored values, the legacy model for a legacy row', () => {
    expect(indexDraftFromStored(schema(), APPLIED)).toEqual({
      embeddingModel: E5,
      chunkSize: '256',
      chunkOverlap: '0',
    })
    expect(indexDraftFromStored(schema(), {})).toEqual({
      embeddingModel: E5,
      chunkSize: '',
      chunkOverlap: '',
    })
  })

  it('sends only what moved, a blank as null', () => {
    const start = indexDraftFromStored(schema(), APPLIED)
    const draft = { ...start, embeddingModel: MINILM, chunkSize: '' }
    expect(draftPatch(['embeddingModel', 'chunkSize', 'chunkOverlap'], start, draft)).toEqual({
      embeddingModel: MINILM,
      chunkSize: null,
    })
  })

  it('names the pending values that differ from the applied ones', () => {
    const pending = { embeddingModel: E5, chunkSize: 128, chunkOverlap: 0 }
    expect(pendingIndexValues(schema(), APPLIED, pending)).toEqual({ chunkSize: '128' })
    expect(pendingIndexValues(schema(), APPLIED, null)).toEqual({})
  })

  it('discards by sending every index key back to its applied value', () => {
    expect(discardPendingPatch(schema(), { collectionName: 'c' })).toEqual({
      embeddingModel: null,
      chunkSize: null,
      chunkOverlap: null,
    })
    expect(discardPendingPatch(schema(), APPLIED)).toEqual({
      embeddingModel: E5,
      chunkSize: 256,
      chunkOverlap: 0,
    })
  })
})

const buttonByText = (text: string) =>
  Array.from(document.body.querySelectorAll('button')).find((b) => b.textContent?.trim() === text)

const typeInto = async (id: string, value: string) => {
  const el = document.body.querySelector<HTMLInputElement>(`#${id}`)!
  el.value = value
  el.dispatchEvent(new Event('input'))
  await flushPromises()
}

describe('IndexSettingsDialog', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    api.update.mockReset().mockResolvedValue({ name: 'news' })
  })

  const mountDialog = async (pending: Record<string, unknown> | null = null) => {
    const wrapper = mount(IndexSettingsDialog, {
      attachTo: document.body,
      props: {
        open: true,
        schema: schema(),
        dataset: { name: 'news', configuration: APPLIED, pending_index_settings: pending },
      },
    })
    await flushPromises()
    return wrapper
  }

  it('asks for confirmation before saving an index change as pending', async () => {
    const wrapper = await mountDialog()
    expect(buttonByText('Save')!.disabled).toBe(true)

    await typeInto('index-chunkSize', '128')
    buttonByText('Save')!.click()
    await flushPromises()

    expect(api.update).not.toHaveBeenCalled()
    expect(document.body.textContent).toContain('Re-ingest needed')

    buttonByText('Save as pending')!.click()
    await flushPromises()

    expect(api.update).toHaveBeenCalledWith('news', { configuration: { chunkSize: 128 } })
    expect(wrapper.emitted('updated')).toHaveLength(1)
  })

  it('edits from the pending settings when some are waiting', async () => {
    await mountDialog({ embeddingModel: E5, chunkSize: 128, chunkOverlap: 0 })
    expect(document.body.querySelector<HTMLInputElement>('#index-chunkSize')!.value).toBe('128')
  })
})

describe('SearchSettingsDialog', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    api.update.mockReset().mockResolvedValue({ name: 'news' })
  })

  it('saves a search setting straight away', async () => {
    const wrapper = mount(SearchSettingsDialog, {
      attachTo: document.body,
      props: {
        open: true,
        fields: searchFields(properties),
        dataset: { name: 'news', configuration: APPLIED },
      },
    })
    await flushPromises()

    await typeInto('index-hnswSearchEf', '200')
    buttonByText('Save')!.click()
    await flushPromises()

    expect(api.update).toHaveBeenCalledWith('news', { configuration: { hnswSearchEf: 200 } })
    expect(wrapper.emitted('updated')).toHaveLength(1)
  })
})
