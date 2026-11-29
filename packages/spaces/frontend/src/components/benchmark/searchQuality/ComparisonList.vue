<script setup lang="ts">
/** The comparisons of this Space, newest first; one in progress shows its progress and can be stopped. */
import { toast } from 'vue-sonner'
import { Trash2 } from 'lucide-vue-next'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { searchQualityApi } from '@/api/endpoints/searchQuality'
import type { Comparison } from '@/api/types/searchQuality'
import { apiErrorDetail } from '@/lib/errors'
import AlertBadge from '../report/AlertBadge.vue'
import { barWidth, count, DASH, dayTime } from '../report/figures'
import {
  bestRecall,
  comparisonTargets,
  isActive,
  progressShare,
  progressText,
  stateLabel,
} from './selectors'

defineProps<{ comparisons: Comparison[] }>()
const emit = defineEmits<{ changed: [] }>()

async function stop(c: Comparison): Promise<void> {
  try {
    await searchQualityApi.cancelComparison(c.id)
  } catch (e) {
    toast.error(apiErrorDetail(e, 'Could not stop the comparison'))
  }
  emit('changed')
}

async function remove(c: Comparison): Promise<void> {
  if (!window.confirm(`Delete “${c.name}”? Its figures go with it.`)) return
  try {
    await searchQualityApi.deleteComparison(c.id)
  } catch (e) {
    toast.error(apiErrorDetail(e, 'Could not delete the comparison'))
  }
  emit('changed')
}
</script>

<template>
  <div class="overflow-x-auto rounded-lg border border-border bg-card">
    <table class="w-full min-w-[720px] text-sm" data-testid="comparison-list">
      <thead class="bg-muted/40 text-xs text-muted-foreground">
        <tr class="border-b border-border">
          <th scope="col" class="px-4 py-2.5 text-left font-medium">Comparison</th>
          <th scope="col" class="px-3 py-2.5 text-left font-medium">Endpoints</th>
          <th scope="col" class="px-3 py-2.5 text-right font-medium">Questions</th>
          <th scope="col" class="px-3 py-2.5 text-right font-medium">Best Recall@5</th>
          <th scope="col" class="px-3 py-2.5 text-left font-medium">Status</th>
          <th scope="col" class="w-20"><span class="sr-only">Actions</span></th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="c in comparisons"
          :key="c.id"
          class="border-b border-border last:border-b-0"
          :class="isActive(c.job) ? 'bg-muted/30' : 'hover:bg-muted/40'"
          data-testid="comparison-row"
        >
          <td class="px-4 py-3 align-top">
            <RouterLink
              :to="{ name: 'search-quality-comparison', params: { id: c.id } }"
              class="font-semibold hover:underline"
            >
              {{ c.name }}
            </RouterLink>
            <div class="text-xs text-muted-foreground">{{ dayTime(c.created_at) }}</div>
            <template v-if="isActive(c.job)">
              <div
                v-if="progressShare(c.job) !== null"
                class="mt-2 h-1 w-full max-w-48 overflow-hidden rounded-full bg-muted"
                role="progressbar"
                :aria-valuenow="Math.round(progressShare(c.job)! * 100)"
                aria-valuemin="0"
                aria-valuemax="100"
              >
                <div
                  class="h-full rounded-full bg-primary transition-[width]"
                  :style="{ width: barWidth(progressShare(c.job)) }"
                />
              </div>
              <div class="mt-1.5 text-xs text-muted-foreground" data-testid="comparison-progress">
                {{ progressText(c.job) }}
              </div>
            </template>
          </td>
          <td class="px-3 py-3 align-top">
            <span v-for="(t, i) in comparisonTargets(c)" :key="t.key" class="block">
              {{ t.name }}
              <span v-if="i === 0" class="text-xs text-muted-foreground">· current</span>
            </span>
          </td>
          <td class="px-3 py-3 text-right align-top tabular-nums">
            {{ count(c.test_set?.item_count) }}
          </td>
          <td class="px-3 py-3 text-right align-top tabular-nums" data-testid="best-recall">
            {{ isActive(c.job) ? DASH : bestRecall(c) }}
          </td>
          <td class="px-3 py-3 align-top">
            <Badge
              v-if="isActive(c.job) || c.job?.state === 'succeeded'"
              variant="outline"
              :class="isActive(c.job) ? 'border-primary text-primary' : ''"
            >
              {{ stateLabel(c.job?.state) }}
            </Badge>
            <AlertBadge v-else :tip="c.job?.error || null">{{
              stateLabel(c.job?.state)
            }}</AlertBadge>
          </td>
          <td class="px-3 py-3 text-right align-top">
            <Button
              v-if="isActive(c.job)"
              variant="outline"
              size="sm"
              data-testid="stop-comparison"
              @click="stop(c)"
            >
              Stop
            </Button>
            <Button
              v-else
              variant="ghost"
              size="icon"
              :aria-label="`Delete ${c.name}`"
              data-testid="delete-comparison"
              @click="remove(c)"
            >
              <Trash2 class="h-4 w-4" />
            </Button>
          </td>
        </tr>
        <tr v-if="!comparisons.length">
          <td colspan="6" class="px-4 py-8 text-center text-muted-foreground">
            No comparison yet.
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>
