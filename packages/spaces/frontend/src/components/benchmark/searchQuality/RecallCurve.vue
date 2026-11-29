<script setup lang="ts">
/** Recall@k for k = 1 … depth, one line per endpoint; a dot at the passages the model gets. */
import { computed } from 'vue'
import { pct } from '../report/figures'

export interface CurveSeries {
  key: string
  name: string
  color: string
  values: (number | null)[]
  /** The passages given to the model; the line carries a dot there. */
  marked: number | null
}

const props = defineProps<{ series: CurveSeries[]; noun: string }>()

const W = 480
const H = 220
const PAD = { left: 40, right: 12, top: 10, bottom: 28 }

const depth = computed(() => Math.max(1, ...props.series.map((s) => s.values.length)))

function x(k: number): number {
  return PAD.left + ((k - 1) / Math.max(1, depth.value - 1)) * (W - PAD.left - PAD.right)
}

function y(v: number): number {
  return PAD.top + (1 - v) * (H - PAD.top - PAD.bottom)
}

const xTicks = computed(() => [1, 5, 10, 15, 20].filter((k) => k <= depth.value))
const yTicks = [0, 0.25, 0.5, 0.75, 1]

const lines = computed(() =>
  props.series.map((s) => {
    const points = s.values
      .map((v, i) => (v === null ? null : `${x(i + 1).toFixed(1)},${y(v).toFixed(1)}`))
      .filter((p): p is string => p !== null)
    const at = s.marked ? s.values[s.marked - 1] : null
    return {
      ...s,
      points: points.join(' '),
      dot: s.marked && typeof at === 'number' ? { cx: x(s.marked), cy: y(at) } : null,
    }
  }),
)

const label = computed(() =>
  props.series
    .map(
      (s) =>
        `${s.name}: ${pct(s.values[4] ?? null)} at 5, ${pct(s.values[s.values.length - 1] ?? null)} at ${depth.value}`,
    )
    .join('; '),
)
</script>

<template>
  <figure class="space-y-2" data-testid="recall-curve">
    <svg
      :viewBox="`0 0 ${W} ${H}`"
      class="h-auto w-full"
      role="img"
      :aria-label="`Share of ${noun} found in the first k results. ${label}`"
    >
      <g class="text-muted-foreground" font-size="10" fill="currentColor">
        <g v-for="t in yTicks" :key="`y${t}`">
          <line
            :x1="PAD.left"
            :x2="W - PAD.right"
            :y1="y(t)"
            :y2="y(t)"
            stroke="currentColor"
            stroke-opacity="0.15"
          />
          <text :x="PAD.left - 6" :y="y(t) + 3" text-anchor="end">{{ pct(t) }}</text>
        </g>
        <text v-for="k in xTicks" :key="`x${k}`" :x="x(k)" :y="H - 12" text-anchor="middle">
          {{ k }}
        </text>
        <text :x="W - PAD.right" :y="H - 1" text-anchor="end">results read (k)</text>
      </g>
      <g v-for="l in lines" :key="l.key" data-testid="curve-line">
        <polyline :points="l.points" fill="none" :stroke="l.color" stroke-width="2" />
        <circle v-if="l.dot" :cx="l.dot.cx" :cy="l.dot.cy" r="4" :fill="l.color" />
      </g>
    </svg>
    <figcaption class="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
      <span v-for="s in series" :key="s.key" class="flex items-center gap-1.5">
        <i class="inline-block h-0.5 w-3 rounded" :style="{ background: s.color }" />
        {{ s.name }}
      </span>
    </figcaption>
  </figure>
</template>
