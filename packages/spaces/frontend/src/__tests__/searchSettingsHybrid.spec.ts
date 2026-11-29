import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import SearchSettingsDialog from '@/components/SearchSettingsDialog.vue'
import { Select } from '@/components/ui/select'
import type { ConfigSchemaProperty, WordIndexStatus } from '@/api/types'
import {
  draftPatch,
  hybridField,
  hybridSettingRow,
  numberErrors,
  searchFields,
} from '@/lib/indexSettings'

const api = vi.hoisted(() => ({
  update: vi.fn(),
  wordIndex: vi.fn(),
  buildWordIndex: vi.fn(),
}))
vi.mock('@/api/endpoints/datasets', () => ({ datasetsApi: api }))

const E5 = 'intfloat/multilingual-e5-large'
const M3 = 'BAAI/bge-m3'

const properties: Record<string, ConfigSchemaProperty> = {
  hnswSearchEf: {
    title: 'HNSW search ef',
    anyOf: [{ type: 'integer', minimum: 1, maximum: 10000 }, { type: 'null' }],
    editable: true,
    section: 'search',
  },
  hybridMode: {
    title: 'Hybrid search',
    description: 'Fuses vector results with a word match',
    type: 'string',
    enum: ['off', 'bm25', 'sparse'],
    default: 'off',
    editable: true,
    section: 'search',
    sparseModels: [M3],
  },
  rrfK: {
    title: 'RRF k',
    anyOf: [{ type: 'integer', minimum: 1, maximum: 1000 }, { type: 'null' }],
    editable: true,
    section: 'search',
    advanced: true,
  },
  hybridLexicalWeight: {
    title: 'Word match weight',
    anyOf: [{ type: 'number', minimum: 0, maximum: 10 }, { type: 'null' }],
    editable: true,
    section: 'search',
    advanced: true,
  },
}

const STATUS: WordIndexStatus = {
  mode: 'off',
  bm25: 'missing',
  chunks: 0,
  sparse_supported: false,
  sparse_chunks: 0,
  sparse_ready: false,
}

describe('hybrid setting helpers', () => {
  it('keeps the mode out of the numeric fields', () => {
    expect(searchFields(properties).map((f) => [f.name, f.advanced, f.integer])).toEqual([
      ['hnswSearchEf', false, true],
      ['rrfK', true, true],
      ['hybridLexicalWeight', true, false],
    ])
    expect(hybridField(properties)).toMatchObject({
      choices: ['off', 'bm25', 'sparse'],
      sparseModels: [M3],
    })
    expect(hybridField({ hnswSearchEf: properties.hnswSearchEf! })).toBeNull()
  })

  it('accepts a decimal weight and sends the mode as text', () => {
    const fields = searchFields(properties)
    expect(numberErrors(fields, { hybridLexicalWeight: '0.5', rrfK: '1.5' })).toEqual({
      rrfK: 'Whole number',
    })
    expect(
      draftPatch(
        ['hybridMode', 'hybridLexicalWeight'],
        { hybridMode: 'off', hybridLexicalWeight: '' },
        { hybridMode: 'bm25', hybridLexicalWeight: '0.5' },
      ),
    ).toEqual({ hybridMode: 'bm25', hybridLexicalWeight: 0.5 })
  })

  it('shows an unset mode as Off', () => {
    expect(hybridSettingRow(hybridField(properties)!, {}).value).toBe('Off')
    expect(hybridSettingRow(hybridField(properties)!, { hybridMode: 'bm25' }).value).toBe(
      'BM25 (word match)',
    )
  })
})

describe('SearchSettingsDialog hybrid search', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    api.update.mockReset().mockResolvedValue({ name: 'news' })
    api.wordIndex.mockReset().mockResolvedValue(STATUS)
    api.buildWordIndex.mockReset().mockResolvedValue({ ...STATUS, bm25: 'building' })
  })

  const mountDialog = async (model: string, configuration: Record<string, unknown> = {}) => {
    const wrapper = mount(SearchSettingsDialog, {
      attachTo: document.body,
      props: {
        open: true,
        fields: searchFields(properties),
        hybrid: hybridField(properties),
        model,
        dataset: { name: 'news', configuration },
      },
    })
    await flushPromises()
    return wrapper
  }

  const options = async (wrapper: ReturnType<typeof mount>) => {
    await wrapper.findComponent(Select).find('button').trigger('keydown', { key: 'ArrowDown' })
    await flushPromises()
    return [...document.body.querySelectorAll<HTMLElement>('[role="option"]')]
  }

  it('offers sparse only for bge-m3', async () => {
    const e5 = await options(await mountDialog(E5))
    const sparse = e5.find((o) => o.dataset.testid === 'hybrid-sparse')!
    expect(sparse.hasAttribute('data-disabled')).toBe(true)
    expect(sparse.title).toBe('Needs a dataset indexed with bge-m3.')

    document.body.innerHTML = ''
    const m3 = await options(await mountDialog(M3))
    expect(
      m3.find((o) => o.dataset.testid === 'hybrid-sparse')!.hasAttribute('data-disabled'),
    ).toBe(false)
  })

  it('saves the mode and shows the BM25 index status', async () => {
    const wrapper = await mountDialog(E5)
    expect(api.wordIndex).toHaveBeenCalledWith('news')
    const status = document.body.querySelector('[data-testid="word-index-status"]')!
    expect(status.textContent).toContain('BM25 index: not built')

    wrapper.findComponent(Select).vm.$emit('update:modelValue', 'bm25')
    await flushPromises()
    const save = [...document.body.querySelectorAll('button')].find(
      (b) => b.textContent?.trim() === 'Save',
    )!
    save.click()
    await flushPromises()
    expect(api.update).toHaveBeenCalledWith('news', { configuration: { hybridMode: 'bm25' } })
  })

  it('builds the index on request', async () => {
    await mountDialog(E5, { hybridMode: 'bm25' })
    document.body.querySelector<HTMLButtonElement>('[data-testid="word-index-build"]')!.click()
    await flushPromises()
    expect(api.buildWordIndex).toHaveBeenCalledWith('news')
    expect(document.body.querySelector('[data-testid="word-index-status"]')!.textContent).toContain(
      'building',
    )
  })

  it('says when sparse weights are missing', async () => {
    api.wordIndex.mockResolvedValue({
      ...STATUS,
      mode: 'sparse',
      bm25: 'ready',
      chunks: 10,
      sparse_supported: true,
      sparse_chunks: 4,
    })
    await mountDialog(M3, { hybridMode: 'sparse' })
    expect(document.body.querySelector('[data-testid="sparse-status"]')!.textContent).toContain(
      '4 of 10 chunks',
    )
  })
})
