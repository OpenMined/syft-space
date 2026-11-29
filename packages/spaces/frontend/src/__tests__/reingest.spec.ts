import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ReingestDialog from '@/components/ReingestDialog.vue'
import type { ReingestProgress } from '@/api/types'
import {
  indexStateHint,
  indexStateLabel,
  reingestModeFor,
  reingestPercent,
  reingestProgressText,
} from '@/lib/reingest'

const api = vi.hoisted(() => ({ reingest: vi.fn() }))
vi.mock('@/api/endpoints/datasets', () => ({ datasetsApi: api }))

const progress = (overrides: Partial<ReingestProgress> = {}): ReingestProgress => ({
  mode: 'rebuild',
  started_at: '2026-11-22T10:00:00Z',
  done: 30,
  total: 120,
  error: null,
  ...overrides,
})

describe('re-ingest labels', () => {
  it('shows progress while re-ingesting', () => {
    expect(indexStateLabel('reingesting', progress())).toBe('Re-ingesting 25%')
    expect(reingestProgressText(progress())).toBe('30 / 120 items')
    expect(reingestProgressText(progress({ mode: 'reembed' }))).toBe('30 / 120 documents')
  })

  it('says starting before the total is known', () => {
    expect(reingestPercent(progress({ total: 0 }))).toBeNull()
    expect(indexStateLabel('reingesting', progress({ total: 0 }))).toBe('Re-ingesting')
    expect(reingestProgressText(null)).toBe('Starting')
  })

  it('explains a failure with the server reason', () => {
    const failed = progress({ error: '3 items failed with the new settings (0 before).' })
    expect(indexStateLabel('reingest_failed', failed)).toBe('Re-ingest failed')
    expect(indexStateHint('reingest_failed', failed)).toContain('3 items failed')
  })

  it('has nothing to say for a current index', () => {
    expect(indexStateLabel('current')).toBeNull()
    expect(indexStateHint(undefined)).toBeNull()
  })

  it('rebuilds local files and re-embeds the other sources', () => {
    expect(reingestModeFor('local_file')).toBe('rebuild')
    expect(reingestModeFor('rss')).toBe('reembed')
  })
})

describe('ReingestDialog', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
    api.reingest.mockReset().mockResolvedValue({ name: 'news', index_state: 'reingesting' })
  })

  const mountDialog = async (pending: Record<string, unknown> | null) => {
    const wrapper = mount(ReingestDialog, {
      attachTo: document.body,
      props: {
        open: true,
        dataset: { name: 'news', dtype: 'local_file', pending_index_settings: pending },
      },
    })
    await flushPromises()
    return wrapper
  }

  const startButton = () =>
    document.body.querySelector<HTMLButtonElement>('[data-testid="reingest-start"]')!

  it('says which settings the index is rebuilt with', async () => {
    await mountDialog({ chunkSize: 128 })
    expect(document.body.textContent).toContain('rebuilt with the pending settings')
    expect(document.body.textContent).toContain('Search keeps using the current index')
  })

  it('starts the re-ingest on confirmation', async () => {
    const wrapper = await mountDialog(null)
    expect(document.body.textContent).toContain('rebuilt with the current settings')

    startButton().click()
    await flushPromises()

    expect(api.reingest).toHaveBeenCalledWith('news')
    expect(wrapper.emitted('started')).toHaveLength(1)
    expect(wrapper.emitted('update:open')).toEqual([[false]])
  })

  it('shows a refusal and stays open', async () => {
    api.reingest.mockRejectedValue({
      isAxiosError: true,
      response: { status: 409, data: { detail: 'A re-ingest of news is already running' } },
    })
    const wrapper = await mountDialog(null)

    startButton().click()
    await flushPromises()

    expect(document.body.textContent).toContain('already running')
    expect(wrapper.emitted('started')).toBeUndefined()
  })
})
