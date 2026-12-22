<template>
  <section
    :id="id"
    class="scroll-mt-4 rounded-lg border border-border bg-card"
    :aria-labelledby="`${id}-title`"
  >
    <div class="flex gap-4 p-5">
      <div
        v-if="step"
        class="flex size-8 shrink-0 items-center justify-center rounded-full bg-primary/10 font-semibold text-primary"
        aria-hidden="true"
      >
        {{ step }}
      </div>
      <div class="flex min-w-0 flex-1 flex-col gap-3.5">
        <div class="space-y-0.5">
          <h2 :id="`${id}-title`" class="text-base font-semibold text-foreground">
            <span v-if="step" class="sr-only">Step {{ step }}: </span>{{ title }}
          </h2>
          <p class="text-sm text-muted-foreground">{{ description }}</p>
        </div>
        <slot />
        <div v-if="$slots.advanced && all" class="flex flex-col" data-testid="all-settings">
          <slot name="advanced" />
        </div>
        <slot name="footer" />
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
/**
 * One section of the Benchmark setup tab. Its less used settings (the advanced
 * slot) show only under All settings. A pipeline step carries its number.
 */
import { useAllSettings } from './detailLevel'

defineProps<{ id: string; step?: number; title: string; description: string }>()

const all = useAllSettings()
</script>
