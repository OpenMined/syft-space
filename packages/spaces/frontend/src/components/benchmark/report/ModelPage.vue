<template>
  <section v-if="report" class="space-y-6" data-testid="screen-ModelPage">
    <div class="space-y-0.5">
      <div class="flex flex-wrap items-center gap-2.5">
        <h1 class="heading-3">{{ name }}</h1>
        <AlertBadge v-if="report.failure" :tip="report.failure.detail" data-testid="model-failure">
          {{ report.failure.label }}
        </AlertBadge>
      </div>
      <p class="max-w-[780px] text-sm text-muted-foreground" data-testid="model-subtitle">
        {{ subtitle }}
      </p>
    </div>

    <div
      class="grid grid-cols-1 rounded-lg border border-border bg-card sm:grid-cols-3 sm:divide-x sm:divide-border"
      data-testid="model-stats"
    >
      <div class="flex flex-col gap-0.5 px-5 py-4">
        <b class="text-2xl font-semibold text-primary tabular-nums">{{
          outOf(report.right_with)
        }}</b>
        <span class="text-sm text-muted-foreground">right with your data</span>
      </div>
      <div class="flex flex-col gap-0.5 px-5 py-4">
        <b class="text-2xl font-semibold tabular-nums">{{ outOf(report.right_alone) }}</b>
        <span class="text-sm text-muted-foreground">right on its own</span>
      </div>
      <div class="flex flex-col gap-0.5 px-5 py-4">
        <b class="text-2xl font-semibold text-primary tabular-nums">{{ liftText }}</b>
        <span class="text-sm text-muted-foreground">added by your data</span>
      </div>
    </div>

    <section class="space-y-2.5" aria-labelledby="answered-title">
      <h2 id="answered-title" class="text-base font-semibold">How it answered</h2>
      <p class="text-sm text-muted-foreground">
        Every answer is graded right, didn’t know, or hallucinated.
      </p>
      <div class="flex flex-col gap-[18px] rounded-lg border border-border bg-card px-5 py-4">
        <div
          v-for="arm in arms"
          :key="arm.key"
          class="flex flex-wrap items-center gap-x-5 gap-y-2"
          :data-testid="`answered-${arm.key}`"
        >
          <b class="w-[200px] shrink-0 text-sm font-medium">{{ arm.label }}</b>
          <div class="flex min-w-0 flex-[1_1_20rem] flex-col gap-1.5">
            <div
              class="flex h-[18px] gap-0.5 overflow-hidden rounded"
              role="img"
              :aria-label="arm.aria"
            >
              <span
                v-for="part in arm.parts"
                v-show="part.n"
                :key="part.key"
                class="block"
                :class="part.bar"
                :style="{ width: share(part.n) }"
              />
            </div>
            <div class="flex flex-wrap gap-x-4 gap-y-1 text-sm text-muted-foreground">
              <Hint v-for="part in arm.parts" :key="part.key" :text="verdictTip(part.key)">
                <span>
                  <b class="font-semibold tabular-nums" :class="part.text">{{ part.n }}</b>
                  {{ part.label }}
                </span>
              </Hint>
            </div>
          </div>
        </div>
        <p class="border-t border-border pt-3 text-sm" data-testid="answered-foot">
          {{ hallucinationText }}
        </p>
      </div>
    </section>

    <section class="space-y-2.5" aria-labelledby="kinds-title">
      <h2 id="kinds-title" class="text-base font-semibold">By kind of question</h2>
      <p class="text-sm text-muted-foreground">Right answers by kind of question.</p>
      <div class="overflow-x-auto rounded-lg border border-border bg-card">
        <table class="w-full min-w-[680px] text-sm">
          <thead class="bg-muted/40 text-xs text-muted-foreground">
            <tr class="border-b border-border">
              <th scope="col" class="px-4 py-2.5 text-left font-medium">Kind of question</th>
              <th scope="col" class="w-[88px] px-2 py-2.5 text-right font-medium">Asked</th>
              <th scope="col" class="w-[88px] px-2 py-2.5 text-right font-medium">On its own</th>
              <th scope="col" class="w-[120px] px-2 py-2.5 text-right font-medium">
                With your data
              </th>
              <th scope="col" class="w-[38%] px-4 py-2.5 text-left font-medium">Difference</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="k in kinds"
              :key="k.generator"
              class="border-b border-border last:border-b-0"
              data-testid="kind-row"
            >
              <td class="px-4 py-3">
                <Hint v-if="isTrick(k.generator)" :text="TRICK_TIP">
                  <span class="cursor-help" data-testid="kind-trick">{{
                    kindLabel(k.generator)
                  }}</span>
                </Hint>
                <template v-else>{{ kindLabel(k.generator) }}</template>
                <Hint v-if="guessText(k.generator)" :text="GUESS_TIP">
                  <span
                    class="ml-1.5 cursor-help text-xs text-muted-foreground"
                    data-testid="kind-guess"
                    >{{ guessText(k.generator) }}</span
                  >
                </Hint>
              </td>
              <td class="px-2 py-3 text-right text-muted-foreground tabular-nums">
                {{ count(k.asked) }}
              </td>
              <td class="px-2 py-3 text-right text-muted-foreground tabular-nums">
                <Hint
                  v-if="k.graded_alone !== k.asked"
                  :text="countedText(k.right_alone, k.graded_alone)"
                >
                  <span class="cursor-help" data-testid="kind-alone-counted">{{
                    pct(k.rate_alone)
                  }}</span>
                </Hint>
                <template v-else>{{ pct(k.rate_alone) }}</template>
              </td>
              <td class="px-2 py-3 text-right tabular-nums">
                <Hint
                  v-if="k.graded_with !== k.asked"
                  :text="countedText(k.right_with, k.graded_with)"
                >
                  <span class="cursor-help" data-testid="kind-with-counted">{{
                    pct(k.rate_with)
                  }}</span>
                </Hint>
                <template v-else>{{ pct(k.rate_with) }}</template>
              </td>
              <td class="px-4 py-3">
                <div class="flex items-center gap-2.5">
                  <span class="block h-2 flex-1 overflow-hidden rounded bg-muted">
                    <span
                      v-if="k.lift !== null"
                      class="block h-full rounded"
                      :class="k.lift < 0 ? 'bg-warning' : 'bg-primary'"
                      data-testid="kind-bar"
                      :style="{ width: `${Math.min(Math.abs(k.lift), 100)}%` }"
                    />
                  </span>
                  <b
                    class="w-10 shrink-0 text-right font-semibold tabular-nums"
                    :class="
                      k.lift !== null && k.lift < 0
                        ? 'text-amber-700 dark:text-amber-400'
                        : 'text-primary'
                    "
                    data-testid="kind-lift"
                  >
                    {{ points(k.lift) }}
                  </b>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <section
      v-if="details && materials.length"
      class="space-y-2.5"
      aria-labelledby="materials-title"
      data-testid="model-materials"
    >
      <h2 id="materials-title" class="text-base font-semibold">By material type</h2>
      <p class="text-sm text-muted-foreground">Right answers by the article’s type.</p>
      <MaterialTypesTable :rows="materials" />
    </section>

    <section class="space-y-2.5" aria-labelledby="closer-title">
      <h2 id="closer-title" class="text-base font-semibold">Look closer</h2>
      <div class="divide-y divide-border overflow-hidden rounded-lg border border-border bg-card">
        <RouterLink
          v-for="link in links"
          :key="link.key"
          :to="link.to"
          class="flex items-center justify-between gap-3 px-5 py-4 transition-colors hover:bg-muted/40"
          :data-testid="`link-${link.key}`"
        >
          <span class="flex min-w-0 flex-col gap-0.5">
            <b class="text-sm font-medium">{{ link.title }}</b>
            <span class="text-sm text-muted-foreground">{{ link.text }}</span>
          </span>
          <ChevronRight class="size-[18px] shrink-0 text-muted-foreground" aria-hidden="true" />
        </RouterLink>
      </div>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { ChevronRight } from 'lucide-vue-next'
import type { BenchmarkTally } from '@/api/types'
import Hint from '../Hint.vue'
import { kindLabel } from '../kinds'
import AlertBadge from './AlertBadge.vue'
import MaterialTypesTable from './details/MaterialTypesTable.vue'
import { useDetails } from './details/useDetails'
import { useRun } from './context'
import { count, DASH, pct, points } from './figures'
import { modelName, vendorName, verdictTip } from './labels'
import { checksLocation, questionsLocation } from './routing'
import { isTrick } from './selectors'
import { compareKinds } from '../questionOrder'
import { GUESS_TIP, guessText } from '../labels'
import { materialRows } from './materialTypes'

const run = useRun()
const details = useDetails()

const report = computed(() => run.modelReport.value)
const name = computed(() => (run.model.value ? modelName(run.model.value) : ''))
const asked = computed(() => report.value?.asked ?? 0)

const subtitle = computed(() => {
  const vendor = run.model.value ? vendorName(run.model.value) : null
  const text = `asked the same ${asked.value} questions twice: on its own, and with your data`
  return vendor ? `${vendor} · ${text}` : text.charAt(0).toUpperCase() + text.slice(1)
})

function outOf(n: number): string {
  return `${n} of ${asked.value}`
}

function share(n: number): string {
  return asked.value ? `${(n / asked.value) * 100}%` : '0%'
}

const liftText = computed(() => {
  const lift = report.value?.lift ?? null
  return lift === null ? DASH : `${points(lift)} points`
})

const PARTS = [
  { key: 'correct', label: 'right', bar: 'bg-primary', text: 'text-foreground' },
  { key: 'abstain', label: 'didn’t know', bar: 'bg-muted-foreground/30', text: 'text-foreground' },
  {
    key: 'hallucinate',
    label: 'hallucinated',
    bar: 'bg-warning',
    text: 'text-amber-700 dark:text-amber-400',
  },
  {
    key: 'web_sourced',
    label: 'from the web',
    bar: 'bg-sky-500/60',
    text: 'text-sky-700 dark:text-sky-400',
  },
  {
    key: 'incomplete',
    label: 'incomplete',
    bar: 'bg-violet-500/50',
    text: 'text-violet-700 dark:text-violet-400',
  },
] as const

/** Shown only where they happened: each comes from one kind of question. */
const OCCASIONAL = new Set<string>(['web_sourced', 'incomplete'])

function parts(t: BenchmarkTally) {
  return PARTS.map((p) => ({ ...p, n: t[p.key] ?? 0 })).filter(
    (p) => !OCCASIONAL.has(p.key) || p.n > 0,
  )
}

const arms = computed(() => {
  const r = report.value
  if (!r) return []
  return [
    { key: 'with', label: 'With your data', tally: r.tally.with },
    { key: 'alone', label: 'On its own', tally: r.tally.alone },
  ].map((a) => {
    const ps = parts(a.tally)
    return {
      key: a.key,
      label: a.label,
      parts: ps,
      aria: `${a.label}: ${ps.map((p) => `${p.n} ${p.label}`).join(', ')}`,
    }
  })
})

const hallucinationText = computed(() => {
  const r = report.value
  if (!r) return ''
  const before = r.tally.alone.hallucinate
  const after = r.tally.with.hallucinate
  const verb = after < before ? 'fell' : 'went'
  return `Hallucinations ${verb} from ${before} to ${after} when the model had your data.`
})

const TRICK_TIP =
  'Right means “I don’t know”: the detail is not in your reporting. Answers that found it on the web are left out.'

/** Where some answers are left out (found on the web, or not measured). */
function countedText(right: number, graded: number): string {
  return `${right} right of ${graded} counted; the others are left out`
}

const kinds = computed(() =>
  [...(report.value?.kinds ?? [])].sort((a, b) => compareKinds(a.generator, b.generator)),
)

const materials = computed(() => materialRows(report.value?.materials))

const links = computed(() => {
  const model = run.model.value ?? ''
  return [
    {
      key: 'questions',
      to: questionsLocation(run.jobId, model),
      title: 'Every question and answer',
      text: `All ${asked.value} questions, both of the model’s answers, and what each judge decided and why`,
    },
    {
      key: 'checks',
      to: checksLocation(run.jobId, model),
      title: 'Reliability checks',
      text: 'Whether it held its answers when challenged, answered the same way twice, and refused questions with no answer',
    },
  ]
})
</script>
