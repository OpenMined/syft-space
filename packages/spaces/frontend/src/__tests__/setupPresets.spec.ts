import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'

import OverviewSection from '@/components/benchmark/setup/OverviewSection.vue'
import SectionNav from '@/components/benchmark/setup/SectionNav.vue'
import {
  BUILT_IN_PRESETS,
  applyPreset,
  changedSections,
  knownValues,
  presetOptions,
  presetValuesOf,
} from '@/components/benchmark/setup/presets'
import type { PresetOption } from '@/components/benchmark/setup/presets'
import {
  SECTIONS,
  familyName,
  namesList,
  problemsBySection,
  sectionSummary,
} from '@/components/benchmark/setup/sections'
import {
  buildRequest,
  formFromTarget,
  sameRequest,
  sectionProblemsOf,
  storedRequest,
  type SetupForm,
} from '@/components/benchmark/setup/setupForm'
import type { BenchmarkTarget } from '@/api/types'

const KINDS = ['qa']

function makeTarget(over: Partial<BenchmarkTarget> = {}): BenchmarkTarget {
  return {
    endpoint_slug: 'news',
    measured: true,
    connection_id: 'c1',
    enabled: true,
    collection: '',
    resolved_collection: '',
    probe: {},
    instrument: {
      subject_models: ['openai/gpt-5.5'],
      judge_model: 'anthropic/claude-opus-5-5',
      filter_model: 'google/gemini-3-pro',
    },
    schedule: '',
    schedule_at: '',
    next_run_at: null,
    defaults: { probe: {}, instrument: {} },
    capabilities: {},
    ...over,
  } as BenchmarkTarget
}

function makeForm(over: Partial<SetupForm> = {}): SetupForm {
  return { ...formFromTarget(makeTarget(), KINDS), ...over }
}

const daily = BUILT_IN_PRESETS.find((p) => p.key === 'daily') as PresetOption

describe('presets', () => {
  it('apply their values and become the start of the settings', () => {
    const form = applyPreset(
      makeForm({ challenge: true, schedule: '24h', disabledKinds: ['qa'] }),
      daily,
    )
    expect(form.preset).toBe('daily')
    expect(form.writeAtMost).toBe(200)
    expect(form.keepAtMost).toBe(100)
    // Every kind of question, no reliability checks, no schedule.
    expect(form.disabledKinds).toEqual([])
    expect(form.challenge).toBe(false)
    expect(form.repeat).toBe(false)
    expect(form.schedule).toBe('')
    // A built-in preset leaves the models alone.
    expect(form.models).toEqual(['openai/gpt-5.5'])
  })

  it('tell which sections differ from them', () => {
    const form = applyPreset(makeForm(), daily)
    expect(changedSections(form, daily).size).toBe(0)
    const changed = changedSections({ ...form, challenge: true, maxJobUsd: 5 }, daily)
    expect([...changed].sort()).toEqual(['checks', 'limits'])
    expect(changedSections(form, null).size).toBe(0)
  })

  it('keep every setting when saved, and match the page once stored and read back', () => {
    const form = makeForm({ judgeTemperature: NaN, repeat: true })
    const stored = JSON.parse(JSON.stringify(presetValuesOf(form)))
    const [option] = presetOptions([
      {
        id: 'p1',
        name: 'Mine',
        description: '',
        values: stored,
        created_at: null,
        updated_at: null,
      },
    ]).filter((p) => !p.builtIn)
    expect(option?.key).toBe('p1')
    const applied = applyPreset(makeForm(), option as PresetOption)
    expect(Number.isNaN(applied.judgeTemperature)).toBe(true)
    expect(changedSections(applied, option as PresetOption).size).toBe(0)
    expect('enabled' in stored || 'collection' in stored || 'preset' in stored).toBe(false)
  })

  it('built-in ones keep reliability checks off and the schedule unset', () => {
    for (const preset of BUILT_IN_PRESETS) {
      expect(preset.values).toMatchObject({ challenge: false, repeat: false, schedule: '' })
    }
  })

  it('leave out stored fields the page no longer has or cannot hold', () => {
    const values = knownValues(makeForm(), {
      retired: 1,
      models: 'not a list',
      windowDays: 3,
    })
    expect(values).toEqual({ windowDays: 3 })
  })

  it('are saved with the endpoint, and an unchanged page holds no changes', () => {
    const target = makeTarget({ preset: 'daily' })
    const form = formFromTarget(target, KINDS)
    expect(form.preset).toBe('daily')
    const request = buildRequest(target, { ...form, preset: 'full' }, KINDS)
    expect(request.preset).toBe('full')
    const saved = { ...target, ...request } as BenchmarkTarget
    expect(
      sameRequest(buildRequest(saved, formFromTarget(saved, KINDS), KINDS), storedRequest(saved)),
    ).toBe(true)
  })
})

describe('sections', () => {
  const ctx = { kinds: KINDS, articles: 212, nameOf: (id: string) => id, presetLine: '' }

  it('sum up what is set in one line', () => {
    const form = makeForm({ windowDays: 1, excludedMaterialTypes: ['wire', 'digest'] })
    expect(sectionSummary('articles', form, ctx)).toBe('Last 1 day · 212 articles · 2 skipped')
    expect(sectionSummary('checks', makeForm({ challenge: false, repeat: false }), ctx)).toBe(
      'Challenge off · repeats off',
    )
    expect(sectionSummary('limits', makeForm({ maxJobUsd: 0, schedule: '' }), ctx)).toBe(
      'No spending cap · off, run by hand',
    )
    expect(sectionSummary('overview', makeForm(), ctx)).toBe('No preset')
  })

  it('name the tested models, then how many more', () => {
    const models = ['a', 'b', 'c', 'd']
    expect(sectionSummary('models', makeForm({ models, contextDocs: 5 }), ctx)).toBe(
      'a, b +2 · 5 excerpts',
    )
    expect(sectionSummary('models', makeForm({ models }), { ...ctx, maxNames: 4 })).toContain(
      'a, b, c, d ·',
    )
    expect(sectionSummary('models', makeForm({ models: [] }), ctx)).toContain('No models')
  })

  it('name models by family in the menu, in full where two share one', () => {
    const full = (id: string) => id
    expect(familyName('anthropic/claude-opus-5-5', full)).toBe('Opus')
    expect(familyName('google/gemini-3.1-pro-preview', full)).toBe('Gemini')
    expect(familyName('acme/unknown-1', full)).toBe('acme/unknown-1')
    expect(
      namesList(['openai/gpt-5.5', 'openai/gpt-5.1', 'anthropic/claude-sonnet-5'], full, 3, true),
    ).toBe('openai/gpt-5.5, openai/gpt-5.1, Sonnet')
    expect(
      namesList(
        ['openai/gpt-5.5', 'anthropic/claude-opus-5-5', 'x-ai/grok-5', 'mistralai/mistral-large-3'],
        full,
        3,
        true,
      ),
    ).toBe('GPT, Opus, Grok +1')
  })

  it('send each problem to the section it is fixed in', () => {
    const form = makeForm({ judgeCount: 2, models: [] })
    const bySection = problemsBySection(sectionProblemsOf(form, KINDS))
    expect(bySection.get('grading')).toEqual(['Pick Judge 2.'])
    expect(bySection.get('models')).toEqual(['Add at least one model to test.'])
  })
})

describe('the section menu', () => {
  const items = SECTIONS.map((s) => ({
    ...s,
    summary: s.title,
    changed: s.id === 'checks',
    problems: s.id === 'grading' ? ['Pick Judge 2.'] : [],
  }))

  it('marks the open section, changes and problems, and opens a section on click', async () => {
    const wrapper = mount(SectionNav, { props: { items, current: 'overview' } })
    expect(wrapper.find('[data-testid="nav-overview"]').attributes('aria-current')).toBe('page')
    expect(wrapper.find('[data-testid="nav-checks"] [data-testid="nav-changed"]').exists()).toBe(
      true,
    )
    expect(
      wrapper.find('[data-testid="nav-grading"] [data-testid="nav-problem"]').text(),
    ).toContain('Pick Judge 2.')
    await wrapper.find('[data-testid="nav-search"]').trigger('click')
    expect(wrapper.emitted('go')?.[0]).toEqual(['search'])
  })
})

describe('the overview', () => {
  const base = {
    presets: presetOptions([]),
    rows: [],
    lastRun: null,
    busy: false,
  }

  it('picks a preset from its tile', async () => {
    const wrapper = mount(OverviewSection, { props: { ...base, current: '', changed: [] } })
    await wrapper.find('[data-testid="preset-full"]').trigger('click')
    const picked = wrapper.emitted('pick')?.[0]?.[0] as PresetOption | undefined
    expect(picked?.key).toBe('full')
  })

  it('names the sections that differ from the chosen preset', () => {
    const wrapper = mount(OverviewSection, {
      props: {
        ...base,
        current: 'daily',
        changed: [{ id: 'checks', title: 'Reliability checks' }],
      },
    })
    expect(wrapper.find('[data-testid="preset-changes"]').text()).toContain(
      'Changed from Daily monitoring: Reliability checks.',
    )
    // A built-in preset can't be overwritten.
    expect(wrapper.find('[data-testid="update-preset"]').exists()).toBe(false)
  })

  it('lets the page keep its values without following the preset', async () => {
    const wrapper = mount(OverviewSection, {
      props: {
        ...base,
        current: 'daily',
        changed: [{ id: 'checks', title: 'Reliability checks' }],
      },
    })
    await wrapper.find('[data-testid="detach-preset"]').trigger('click')
    expect(wrapper.emitted('detach')).toHaveLength(1)
  })

  it('saves the page as a new preset under a name', async () => {
    const wrapper = mount(OverviewSection, { props: { ...base, current: '', changed: [] } })
    await wrapper.find('[data-testid="save-preset"]').trigger('click')
    await wrapper.find('[data-testid="preset-name"]').setValue('la diaria weekly')
    await wrapper.find('[data-testid="preset-form"]').trigger('submit')
    expect(wrapper.emitted('saveAs')?.[0]).toEqual([{ name: 'la diaria weekly', description: '' }])
  })
})
