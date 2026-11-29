import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import CreateDatasetDialogSimple from '@/components/CreateDatasetDialogSimple.vue'
import IndexSettingsFields from '@/components/IndexSettingsFields.vue'
import type { ConfigSchemaProperty } from '@/api/types'
import {
  indexConfiguration,
  indexDraftErrors,
  indexKeys,
  indexSchema,
  initialIndexDraft,
  resolvedIndexSettings,
  type IndexSchema,
} from '@/lib/indexSettings'

const api = vi.hoisted(() => ({ getType: vi.fn(), create: vi.fn() }))
vi.mock('@/api/endpoints/datasets', () => ({ datasetsApi: api }))
vi.mock('vue-sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

const E5 = 'intfloat/multilingual-e5-large'
const MINILM = 'sentence-transformers/all-MiniLM-L6-v2'

// The ChromaDB store's index properties, as the backend schema prints them.
const properties: Record<string, ConfigSchemaProperty> = {
  collectionName: { type: 'string', axis: 'vector_store' },
  embeddingModel: {
    title: 'Embedding model',
    description: 'Model that embeds chunks and queries; sets the vector size',
    anyOf: [{ type: 'string', enum: [MINILM, E5] }, { type: 'null' }],
    axis: 'vector_store',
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
    description: "Chunk length in the model's tokens, overlap included",
    anyOf: [{ type: 'integer', minimum: 16 }, { type: 'null' }],
    axis: 'vector_store',
    section: 'index',
  },
  chunkOverlap: {
    title: 'Overlap',
    type: 'integer',
    minimum: 0,
    axis: 'vector_store',
    section: 'index',
  },
  hnswConstructionEf: {
    title: 'HNSW construction ef',
    anyOf: [{ type: 'integer', minimum: 4, maximum: 2000 }, { type: 'null' }],
    axis: 'vector_store',
    section: 'index',
    advanced: true,
  },
}

const schema = (): IndexSchema => indexSchema(properties)!

describe('indexSchema', () => {
  it('reads the models and the numeric fields with their bounds', () => {
    const s = schema()
    expect(s.models.map((m) => m.value)).toEqual([MINILM, E5])
    expect(s.createDefault).toBe(E5)
    expect(s.numbers.map((f) => [f.name, f.min, f.max, f.advanced])).toEqual([
      ['chunkSize', 16, undefined, false],
      ['chunkOverlap', 0, undefined, false],
      ['hnswConstructionEf', 4, 2000, true],
    ])
  })

  it('is null for a type without index settings', () => {
    expect(indexSchema({ collectionName: { type: 'string' } })).toBeNull()
  })

  it('names the keys the generic configuration list should skip', () => {
    expect([...indexKeys(properties)]).toEqual([
      'embeddingModel',
      'chunkSize',
      'chunkOverlap',
      'hnswConstructionEf',
    ])
  })
})

describe('index draft', () => {
  it('starts on the default model with every number left to its default', () => {
    expect(initialIndexDraft(schema())).toEqual({
      embeddingModel: E5,
      chunkSize: '',
      chunkOverlap: '',
      hnswConstructionEf: '',
    })
  })

  it('sends the model and only the numbers that were typed', () => {
    const draft = { ...initialIndexDraft(schema()), chunkSize: '128', chunkOverlap: '' }
    expect(indexConfiguration(schema(), draft)).toEqual({ embeddingModel: E5, chunkSize: 128 })
  })

  it("refuses a chunk larger than the model's window", () => {
    const draft = { ...initialIndexDraft(schema()), embeddingModel: MINILM, chunkSize: '300' }
    expect(indexDraftErrors(schema(), draft)).toEqual({ chunkSize: 'At most 254 for this model' })
  })

  it("measures overlap against the model's default chunk when none is typed", () => {
    const draft = { ...initialIndexDraft(schema()), chunkOverlap: '129' }
    expect(indexDraftErrors(schema(), draft)).toEqual({
      chunkOverlap: 'At most 128 (half the chunk)',
    })
  })

  it('applies the schema bounds and whole numbers', () => {
    const draft = {
      ...initialIndexDraft(schema()),
      chunkSize: '8',
      hnswConstructionEf: '2.5',
    }
    expect(indexDraftErrors(schema(), draft)).toEqual({
      chunkSize: 'At least 16',
      hnswConstructionEf: 'Whole number',
    })
  })
})

describe('resolvedIndexSettings', () => {
  it('shows the stored settings', () => {
    const rows = resolvedIndexSettings(schema(), {
      embeddingModel: MINILM,
      chunkSize: 200,
      chunkOverlap: 20,
      hnswConstructionEf: 300,
    })
    expect(rows.map((r) => r.value)).toEqual([
      'all-MiniLM-L6-v2 (English) · 384d',
      '200',
      '20',
      '300',
    ])
  })

  it('explains the legacy chunking in a hint', () => {
    const rows = resolvedIndexSettings(schema(), {})
    expect(rows.find((r) => r.key === 'chunkSize')?.hint).toContain('all-MiniLM-L6-v2 tokens')
    expect(rows.find((r) => r.key === 'embeddingModel')?.hint).toBeUndefined()
  })

  it('shows a new dataset without a stored chunk at its model default', () => {
    const rows = resolvedIndexSettings(schema(), { embeddingModel: E5 })
    const chunk = rows.find((r) => r.key === 'chunkSize')!
    expect([chunk.value, chunk.hint]).toEqual(['256', undefined])
  })

  it('resolves a dataset from before the settings to the legacy model', () => {
    const rows = resolvedIndexSettings(schema(), { collectionName: 'abc' })
    expect(rows.map((r) => [r.label, r.value])).toEqual([
      ['Embedding model', 'multilingual-e5-large · 1024d'],
      ['Chunk size', '256 (all-MiniLM-L6-v2 tokenizer)'],
      ['Overlap', '0'],
      ['HNSW construction ef', 'Default'],
    ])
  })
})

describe('IndexSettingsFields', () => {
  const mountFields = (draft = initialIndexDraft(schema()), errors = {}) =>
    mount(IndexSettingsFields, { props: { schema: schema(), draft, errors } })

  it('shows the default chunk of the chosen model as the placeholder', () => {
    const wrapper = mountFields({ ...initialIndexDraft(schema()), embeddingModel: MINILM })
    expect(wrapper.find('#index-chunkSize').attributes('placeholder')).toBe('254')
    expect(wrapper.find('#index-chunkOverlap').attributes('placeholder')).toBe('0')
  })

  it('keeps HNSW under Advanced', () => {
    const wrapper = mountFields()
    const advanced = wrapper.find('details')
    expect(advanced.find('summary').text()).toBe('Advanced')
    expect(advanced.find('#index-hnswConstructionEf').exists()).toBe(true)
    expect(advanced.find('#index-chunkSize').exists()).toBe(false)
  })

  it('emits the whole draft on an edit', async () => {
    const wrapper = mountFields()
    await wrapper.find('#index-chunkSize').setValue('128')
    const updates = wrapper.emitted('update') ?? []
    expect(updates[updates.length - 1]?.[0]).toMatchObject({
      embeddingModel: E5,
      chunkSize: '128',
    })
  })

  it('prints errors under their field', () => {
    const wrapper = mountFields(initialIndexDraft(schema()), { chunkSize: 'At least 16' })
    expect(wrapper.text()).toContain('At least 16')
  })
})

// Selecting files is the picker's job; the stub selects one on mount.
const SourceBrowserStub = defineComponent({
  props: { modelValue: { type: Array, default: () => [] } },
  emits: ['update:modelValue'],
  mounted() {
    this.$emit('update:modelValue', ['/docs/a.md'])
  },
  render: () => h('div'),
})

describe('CreateDatasetDialogSimple', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    api.getType.mockReset().mockResolvedValue({ name: 'local_file', config_schema: { properties } })
    api.create.mockReset().mockResolvedValue({})
  })

  const mountDialog = async () => {
    const wrapper = mount(CreateDatasetDialogSimple, {
      attachTo: document.body,
      props: { open: true, sourceType: 'local_file' },
      global: { stubs: { SourceBrowser: SourceBrowserStub } },
    })
    await flushPromises()
    return wrapper
  }

  const input = (id: string) => document.body.querySelector<HTMLInputElement>(`#${id}`)!
  const type = async (id: string, value: string) => {
    const el = input(id)
    el.value = value
    el.dispatchEvent(new Event('input'))
    await flushPromises()
  }
  const createButton = () =>
    Array.from(document.body.querySelectorAll('button')).find(
      (b) => b.textContent?.trim() === 'Add Data Source',
    )!

  it('sends the index settings with the configuration', async () => {
    await mountDialog()
    await type('dataset-name', 'news')
    await type('index-chunkSize', '128')
    await type('index-chunkOverlap', '16')

    createButton().click()
    await flushPromises()

    expect(api.create).toHaveBeenCalledTimes(1)
    expect(api.create.mock.calls[0]![0].configuration).toEqual({
      embeddingModel: E5,
      chunkSize: 128,
      chunkOverlap: 16,
    })
  })

  it('does not render the model as a generic option', async () => {
    await mountDialog()
    expect(document.body.querySelector('#option-embeddingModel')).toBeNull()
    expect(input('index-embeddingModel')).not.toBeNull()
  })

  it('holds create back while a setting is invalid', async () => {
    await mountDialog()
    await type('dataset-name', 'news')
    await type('index-chunkSize', '9999')
    expect(createButton().disabled).toBe(true)
  })
})
