<template>
  <Hint v-if="text" :text="LIKELY_TIP" :focusable="focusable">
    <span
      class="cursor-help text-xs font-normal whitespace-nowrap text-muted-foreground tabular-nums"
      data-testid="lift-range"
      >{{ text }}</span
    >
  </Hint>
</template>

<script setup lang="ts">
/** The lift's likely range, muted, with what it means in a tooltip; nothing when not computed. */
import { computed } from 'vue'
import Hint from '../Hint.vue'
import { likelyText } from './figures'
import { LIKELY_TIP } from './labels'

const props = withDefaults(
  defineProps<{ low?: number | null; high?: number | null; focusable?: boolean }>(),
  { low: null, high: null, focusable: true },
)

const text = computed(() => likelyText(props.low, props.high))
</script>
