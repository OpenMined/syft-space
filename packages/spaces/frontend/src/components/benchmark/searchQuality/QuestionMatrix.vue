<script setup lang="ts">
/** Questions × endpoints: the rank of the first hit or a miss; a row opens what each search returned. */
import { computed, ref } from 'vue'
import { Checkbox } from '@/components/ui/checkbox'
import { Button } from '@/components/ui/button'
import type { ComparisonMatrix, MatrixItem, RetrievalView } from '@/api/types/searchQuality'
import Hint from '../Hint.vue'
import { kindLabel } from '../kinds'
import { cellLabel, K } from './selectors'

const props = defineProps<{
  matrix: ComparisonMatrix
  names: Record<string, string>
  view: RetrievalView
}>()

const PAGE = 50
const RETURNED_SHOWN = 5

const onlyDiffering = ref(false)
const open = ref<number | null>(null)
const shown = ref(PAGE)

function differs(item: MatrixItem): boolean {
  const hits = props.matrix.targets.map(
    (key) => cellLabel(item.targets[key], props.view, item.has_passage).tone,
  )
  return hits.some((t) => t === 'hit') && hits.some((t) => t === 'miss')
}

const rows = computed(() =>
  props.matrix.items.filter((item) => !onlyDiffering.value || differs(item)),
)

const TONE = {
  hit: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-400',
  miss: 'bg-destructive/10 text-destructive',
  muted: 'text-muted-foreground',
} as const

function gold(item: MatrixItem, file: string): boolean {
  return item.gold_files.includes(file)
}

function toggle(position: number): void {
  open.value = open.value === position ? null : position
}
</script>

<template>
  <div class="space-y-2.5" data-testid="question-matrix">
    <label class="flex w-fit cursor-pointer items-center gap-1.5 text-xs text-muted-foreground">
      <Checkbox v-model="onlyDiffering" data-testid="only-differing" />
      Only questions where the endpoints differ
    </label>
    <div class="overflow-x-auto rounded-lg border border-border bg-card">
      <table class="w-full min-w-[640px] text-sm">
        <thead class="bg-muted/40 text-xs text-muted-foreground">
          <tr class="border-b border-border">
            <th scope="col" class="px-4 py-2.5 text-left font-medium">Question</th>
            <th
              v-for="key in matrix.targets"
              :key="key"
              scope="col"
              class="px-3 py-2.5 text-center font-medium"
            >
              {{ names[key] ?? key }}
            </th>
          </tr>
        </thead>
        <tbody>
          <template v-for="item in rows.slice(0, shown)" :key="item.position">
            <tr
              class="cursor-pointer border-b border-border transition-colors last:border-b-0 hover:bg-muted/40"
              data-testid="matrix-row"
              :aria-expanded="open === item.position"
              @click="toggle(item.position)"
            >
              <td class="max-w-md px-4 py-2.5">
                <div class="truncate">{{ item.question ?? item.gold_files.join(', ') }}</div>
                <div class="text-xs text-muted-foreground">{{ kindLabel(item.kind) }}</div>
              </td>
              <td v-for="key in matrix.targets" :key="key" class="px-3 py-2.5 text-center">
                <Hint
                  :text="cellLabel(item.targets[key], view, item.has_passage).tip"
                  :focusable="false"
                >
                  <span
                    class="inline-block min-w-12 rounded px-1.5 py-0.5 text-xs tabular-nums"
                    :class="TONE[cellLabel(item.targets[key], view, item.has_passage).tone]"
                    data-testid="matrix-cell"
                  >
                    {{ cellLabel(item.targets[key], view, item.has_passage).text }}
                  </span>
                </Hint>
              </td>
            </tr>
            <tr v-if="open === item.position" class="border-b border-border bg-muted/20">
              <td :colspan="matrix.targets.length + 1" class="space-y-3 px-4 py-3">
                <p v-if="item.answer" class="text-xs">
                  <span class="text-muted-foreground">Answer:</span> {{ item.answer }}
                </p>
                <p class="text-xs">
                  <span class="text-muted-foreground">Source:</span>
                  {{ item.gold_files.join(', ') || '—' }}
                </p>
                <div
                  v-for="key in matrix.targets"
                  :key="key"
                  class="space-y-1"
                  data-testid="returned"
                >
                  <b class="text-xs font-semibold">{{ names[key] ?? key }}</b>
                  <ol class="space-y-1 text-xs">
                    <li
                      v-for="(r, i) in (item.targets[key]?.returned ?? []).slice(0, RETURNED_SHOWN)"
                      :key="i"
                      class="flex gap-2"
                    >
                      <span class="w-6 shrink-0 text-right text-muted-foreground tabular-nums"
                        >#{{ i + 1 }}</span
                      >
                      <span class="min-w-0 flex-1">
                        <span
                          :class="gold(item, r.file_name) ? 'font-semibold text-primary' : ''"
                          >{{ r.file_name }}</span
                        >
                        <span class="text-muted-foreground"> · {{ r.score.toFixed(2) }}</span>
                        <span v-if="r.text" class="line-clamp-2 block text-muted-foreground">{{
                          r.text
                        }}</span>
                      </span>
                    </li>
                    <li
                      v-if="!(item.targets[key]?.returned ?? []).length"
                      class="text-muted-foreground"
                    >
                      Nothing returned.
                    </li>
                  </ol>
                </div>
              </td>
            </tr>
          </template>
          <tr v-if="!rows.length">
            <td
              :colspan="matrix.targets.length + 1"
              class="px-4 py-6 text-center text-muted-foreground"
            >
              No question here.
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="flex items-center justify-between text-xs text-muted-foreground">
      <span>A rank within the top {{ K }} is a hit. Source articles are highlighted.</span>
      <Button
        v-if="rows.length > shown"
        variant="outline"
        size="sm"
        data-testid="matrix-more"
        @click="shown += PAGE"
      >
        Show more
      </Button>
    </div>
  </div>
</template>
