<template>
  <nav aria-label="Setup sections" class="flex flex-col gap-px" data-testid="section-nav">
    <template v-for="item in items" :key="item.id">
      <div
        v-if="item.group"
        class="px-3 pt-3 pb-1 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase"
      >
        {{ item.group }}
      </div>
      <button
        type="button"
        class="relative flex w-full flex-col items-start gap-0.5 rounded-md px-3 py-2 text-left transition-colors"
        :class="item.id === current ? 'bg-primary/10' : 'hover:bg-muted'"
        :aria-current="item.id === current ? 'page' : undefined"
        :data-testid="`nav-${item.id}`"
        @click="emit('go', item.id)"
      >
        <span
          v-if="item.id === current"
          class="absolute inset-y-1 left-0 w-0.5 rounded-full bg-primary"
          aria-hidden="true"
        />
        <span class="flex w-full items-center justify-between gap-2">
          <span class="text-sm font-medium text-foreground">
            <span v-if="item.step" class="text-muted-foreground">{{ item.step }}. </span
            >{{ item.title }}
          </span>
          <span class="flex shrink-0 items-center gap-1.5">
            <span
              v-if="item.changed"
              class="rounded px-1.5 text-[11px] font-medium text-amber-800 bg-amber-500/15 dark:text-amber-300"
              data-testid="nav-changed"
            >
              changed
            </span>
            <span
              v-if="item.problems.length"
              class="size-2 rounded-full bg-destructive"
              :title="item.problems.join(' ')"
              data-testid="nav-problem"
            >
              <span class="sr-only">Needs fixing: {{ item.problems.join(' ') }}</span>
            </span>
          </span>
        </span>
        <span class="text-xs leading-snug text-muted-foreground">{{ item.summary }}</span>
      </button>
    </template>
  </nav>
</template>

<script setup lang="ts">
/**
 * The setup page's sections, one open at a time: each with what is set there,
 * whether it differs from the preset, and whether it holds something to fix.
 */
import type { SectionId } from './setupForm'

export interface NavItem {
  id: SectionId
  title: string
  step?: number
  group?: string
  summary: string
  changed: boolean
  problems: string[]
}

defineProps<{ items: NavItem[]; current: SectionId }>()

const emit = defineEmits<{ go: [id: SectionId] }>()
</script>
