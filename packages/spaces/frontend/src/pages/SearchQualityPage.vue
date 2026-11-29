<script setup lang="ts">
/** Search quality: compare how well endpoints' searches find the answers to one test set. */
import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Plus } from 'lucide-vue-next'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import PageHeader from '@/components/ui/PageHeader.vue'
import { searchQualityApi } from '@/api/endpoints/searchQuality'
import type { Comparison } from '@/api/types/searchQuality'
import { apiErrorDetail } from '@/lib/errors'
import ComparisonList from '@/components/benchmark/searchQuality/ComparisonList.vue'
import ComparisonReport from '@/components/benchmark/searchQuality/ComparisonReport.vue'
import NewComparison from '@/components/benchmark/searchQuality/NewComparison.vue'
import { isActive } from '@/components/benchmark/searchQuality/selectors'

const POLL_MS = 5000

const route = useRoute()
const router = useRouter()
const id = computed(() => (typeof route.params.id === 'string' ? route.params.id : null))

const comparisons = ref<Comparison[]>([])
const error = ref<string | null>(null)
const creating = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined

async function refresh(): Promise<void> {
  clearTimeout(timer)
  try {
    comparisons.value = await searchQualityApi.listComparisons()
    error.value = null
  } catch (e) {
    error.value = apiErrorDetail(e, 'Could not load the comparisons')
  }
  if (!id.value && comparisons.value.some((c) => isActive(c.job))) {
    timer = setTimeout(refresh, POLL_MS)
  }
}

watch(
  id,
  (open) => {
    if (!open) void refresh()
    else clearTimeout(timer)
  },
  { immediate: true },
)
onUnmounted(() => clearTimeout(timer))

function started(comparison: Comparison): void {
  creating.value = false
  void router.push({ name: 'search-quality-comparison', params: { id: comparison.id } })
}
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-6 p-6">
    <ComparisonReport v-if="id" :id="id" />
    <template v-else>
      <PageHeader>
        <template #title>Search quality</template>
        <template #description>
          How often each endpoint's search finds the answer, and how long it takes.
        </template>
      </PageHeader>

      <div v-if="!creating" class="flex justify-end">
        <Button data-testid="new-comparison-button" @click="creating = true">
          <Plus class="mr-1.5 h-4 w-4" />
          New comparison
        </Button>
      </div>
      <NewComparison v-else @started="started" @cancel="creating = false" />

      <Alert v-if="error" variant="destructive">
        <AlertDescription>{{ error }}</AlertDescription>
      </Alert>
      <ComparisonList :comparisons="comparisons" @changed="refresh" />
    </template>
  </div>
</template>
