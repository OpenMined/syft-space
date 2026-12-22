<template>
  <div class="overflow-x-auto rounded-lg border border-border bg-card">
    <table class="w-full text-sm" :class="build ? 'min-w-[52rem]' : 'min-w-[38rem]'">
      <thead class="bg-muted/40 text-xs text-muted-foreground">
        <tr class="border-b border-border">
          <th scope="col" class="px-4 py-2.5 text-left font-medium">Material type</th>
          <template v-if="build">
            <th scope="col" class="px-2 py-2.5 text-right font-medium">
              <Hint text="Articles of this type in play; excluded ones included.">
                <span>Articles</span>
              </Hint>
            </th>
            <th scope="col" class="px-2 py-2.5 text-right font-medium">Written</th>
            <th scope="col" class="px-2 py-2.5 text-right font-medium">
              <Hint text="Questions kept of those written: not rejected by a check.">
                <span>Yield</span>
              </Hint>
            </th>
          </template>
          <th scope="col" class="px-2 py-2.5 text-right font-medium">Asked</th>
          <th scope="col" class="px-2 py-2.5 text-right font-medium">On its own</th>
          <th scope="col" class="px-2 py-2.5 text-right font-medium">With your data</th>
          <th scope="col" class="px-4 py-2.5 text-right font-medium">Difference</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="r in rows"
          :key="r.material_type"
          class="border-b border-border last:border-b-0"
          data-testid="material-row"
        >
          <td class="px-4 py-2.5">
            {{ materialLabel(r.material_type) }}
            <Hint v-if="excludedOf(r)" text="Articles of this type got no questions in this run.">
              <span
                class="ml-1.5 cursor-help text-xs text-muted-foreground"
                data-testid="material-excluded"
                >{{ excludedOf(r) }} excluded</span
              >
            </Hint>
          </td>
          <template v-if="build">
            <td class="px-2 py-2.5 text-right text-muted-foreground tabular-nums">
              {{ count(buildOf(r).articles) }}
            </td>
            <td class="px-2 py-2.5 text-right text-muted-foreground tabular-nums">
              {{ count(buildOf(r).written) }}
            </td>
            <td class="px-2 py-2.5 text-right tabular-nums" data-testid="material-yield">
              <Hint
                v-if="typeof buildOf(r).yield === 'number'"
                :text="`${count(buildOf(r).kept)} of ${count(buildOf(r).written)} kept`"
              >
                <span class="cursor-help">{{ pct(buildOf(r).yield) }}</span>
              </Hint>
              <template v-else>{{ DASH }}</template>
            </td>
          </template>
          <td class="px-2 py-2.5 text-right text-muted-foreground tabular-nums">
            {{ count(r.asked) }}
          </td>
          <td class="px-2 py-2.5 text-right text-muted-foreground tabular-nums">
            <Hint :text="countedText(r.right_alone, r.graded_alone)">
              <span class="cursor-help">{{ pct(r.rate_alone) }}</span>
            </Hint>
          </td>
          <td class="px-2 py-2.5 text-right tabular-nums">
            <Hint :text="countedText(r.right_with, r.graded_with)">
              <span class="cursor-help">{{ pct(r.rate_with) }}</span>
            </Hint>
          </td>
          <td
            class="px-4 py-2.5 text-right font-semibold tabular-nums"
            :class="
              r.lift !== null && r.lift < 0 ? 'text-amber-700 dark:text-amber-400' : 'text-primary'
            "
            data-testid="material-lift"
          >
            {{ points(r.lift) }}
            <span class="ml-1.5"><LiftRange :low="r.lift_low" :high="r.lift_high" /></span>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<script setup lang="ts">
import type { BenchmarkMaterialFigures, BenchmarkMaterialRow } from '@/api/types'
import Hint from '../../Hint.vue'
import LiftRange from '../LiftRange.vue'
import { count, DASH, pct, points } from '../figures'
import { materialLabel } from '../materialTypes'

/** `build`: rows carry the build's articles, written and kept (the run's own table). */
withDefaults(defineProps<{ rows: BenchmarkMaterialFigures[]; build?: boolean }>(), {
  build: false,
})

function buildOf(r: BenchmarkMaterialFigures): Partial<BenchmarkMaterialRow> {
  return r as Partial<BenchmarkMaterialRow>
}

function excludedOf(r: BenchmarkMaterialFigures): number {
  return buildOf(r).excluded ?? 0
}

function countedText(right: number, graded: number): string {
  return `${right} right of ${graded} graded`
}
</script>
