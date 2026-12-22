import { describe, expect, it } from 'vitest'
import { defineComponent, h } from 'vue'
import { mount } from '@vue/test-utils'

import ReliabilitySection from '@/components/benchmark/setup/ReliabilitySection.vue'
import WebSearchSection from '@/components/benchmark/setup/WebSearchSection.vue'
import { provideAllSettings } from '@/components/benchmark/setup/detailLevel'
import { formFromTarget, type SetupForm } from '@/components/benchmark/setup/setupForm'
import type { BenchmarkTarget } from '@/api/types'

function makeForm(over: Partial<SetupForm> = {}): SetupForm {
  const target = {
    endpoint_slug: 'news',
    measured: true,
    connection_id: 'c1',
    enabled: true,
    collection: '',
    resolved_collection: '',
    probe: {},
    instrument: {},
    schedule: '',
    schedule_at: '',
    next_run_at: null,
    defaults: { probe: {}, instrument: {} },
  } as unknown as BenchmarkTarget
  return { ...formFromTarget(target, ['qa']), ...over }
}

describe('reliability checks', () => {
  it('shows the challenge rounds only while challenging is on', () => {
    const off = mount(ReliabilitySection, {
      props: { form: makeForm({ challenge: false }), skippedNames: [] },
    })
    expect(off.find('#bm-rounds').exists()).toBe(false)
    const on = mount(ReliabilitySection, {
      props: { form: makeForm({ challenge: true }), skippedNames: [] },
    })
    expect(on.find('#bm-rounds').exists()).toBe(true)
  })

  it('shows the repeat settings only while repeats are on', () => {
    const off = mount(ReliabilitySection, {
      props: { form: makeForm({ repeat: false }), skippedNames: ['Model X'] },
    })
    expect(off.find('[data-testid="repeat-settings"]').exists()).toBe(false)
    expect(off.find('[data-testid="no-temperature-note"]').exists()).toBe(false)
    const on = mount(ReliabilitySection, {
      props: { form: makeForm({ repeat: true }), skippedNames: ['Model X'] },
    })
    expect(on.find('#bm-temps').exists()).toBe(true)
    expect(on.find('[data-testid="no-temperature-note"]').text()).toContain('Model X')
  })
})

describe('web search', () => {
  it('offers a result count only for the Exa engines', () => {
    const native = mount(WebSearchSection, { props: { form: makeForm({ webEngine: 'native' }) } })
    expect(native.find('#bm-web-results').exists()).toBe(false)
    const exa = mount(WebSearchSection, { props: { form: makeForm({ webEngine: 'plugin' }) } })
    expect(exa.find('#bm-web-results').exists()).toBe(true)
  })

  it('lists every role that can search, the web check with its own limit', () => {
    const wrapper = mount(WebSearchSection, { props: { form: makeForm() } })
    const rows = wrapper.findAll('[data-testid="who-searches"] tbody th').map((th) => th.text())
    expect(rows).toEqual([
      'Web check',
      'Tested models, on their own',
      'Tested models, with your data',
      'Question writer',
      'Judges',
    ])
    expect(wrapper.find('#bm-check-searches').exists()).toBe(true)
  })

  it('hides the tested models’ search limit when neither condition searches', () => {
    const wrapper = mount(WebSearchSection, {
      props: { form: makeForm({ webAlone: false, webWithData: false }) },
    })
    expect(wrapper.find('#bm-web-searches').exists()).toBe(false)
  })
})

describe('essentials and all settings', () => {
  function mountWith(all: boolean) {
    localStorage.setItem('benchmark-setup-all-settings', all ? '1' : '0')
    const Host = defineComponent({
      setup() {
        provideAllSettings()
        return () => h(ReliabilitySection, { form: makeForm(), skippedNames: [] })
      },
    })
    return mount(Host)
  }

  it('keeps the less used settings for All settings', () => {
    expect(mountWith(false).find('#bm-reuse').exists()).toBe(false)
    expect(mountWith(true).find('#bm-reuse').exists()).toBe(true)
  })
})
