<script setup lang="ts">
/** Recall@5 against median search time, one point per endpoint. */
import { computed } from 'vue'
import { pct } from '../report/figures'
import { ms } from './selectors'

export interface LatencyPoint {
  key: string
  name: string
  color: string
  latency: number | null
  recall: number | null
}

const props = defineProps<{ points: LatencyPoint[]; noun: string }>()

const W = 480
const H = 220
const PAD = { left: 40, right: 16, top: 10, bottom: 28 }

const drawn = computed(() =>
  props.points.filter(
    (p): p is LatencyPoint & { latency: number; recall: number } =>
      p.latency !== null && p.recall !== null,
  ),
)

const top = computed(() => Math.max(1, ...drawn.value.map((p) => p.latency)) * 1.15)

function x(v: number): number {
  return PAD.left + (v / top.value) * (W - PAD.left - PAD.right)
}

function y(v: number): number {
  return PAD.top + (1 - v) * (H - PAD.top - PAD.bottom)
}

const xTicks = computed(() => [0, 0.25, 0.5, 0.75, 1].map((f) => f * top.value))
const yTicks = [0, 0.25, 0.5, 0.75, 1]

const label = computed(() =>
  drawn.value.map((p) => `${p.name}: ${pct(p.recall)} at ${ms(p.latency)}`).join('; '),
)
</script>

<template>
  <figure class="space-y-2" data-testid="quality-latency">
    <svg
      :viewBox="`0 0 ${W} ${H}`"
      class="h-auto w-full"
      role="img"
      :aria-label="`${noun} in the top 5 against median search time. ${label}`"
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
        <text v-for="t in xTicks" :key="`x${t}`" :x="x(t)" :y="H - 12" text-anchor="middle">
          {{ Math.round(t) }}
        </text>
        <text :x="W - PAD.right" :y="H - 1" text-anchor="end">median search time, ms</text>
      </g>
      <g v-for="p in drawn" :key="p.key" data-testid="latency-point">
        <circle :cx="x(p.latency)" :cy="y(p.recall)" r="5" :fill="p.color" />
        <text :x="x(p.latency) + 8" :y="y(p.recall) + 3" font-size="10" class="fill-foreground">
          {{ p.name }}
        </text>
      </g>
    </svg>
  </figure>
</template>
