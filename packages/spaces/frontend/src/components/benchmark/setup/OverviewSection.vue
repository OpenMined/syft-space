<template>
  <SetupStep
    id="bm-overview"
    title="Overview"
    description="Start from a preset; every section follows it until you change something there."
  >
    <div
      role="group"
      aria-label="Presets"
      class="grid gap-2.5 sm:grid-cols-2"
      data-testid="preset-tiles"
    >
      <button
        v-for="option in presets"
        :key="option.key"
        type="button"
        class="flex flex-col items-start gap-1 rounded-lg border px-4 py-3 text-left transition-colors"
        :class="
          option.key === current
            ? 'border-primary bg-primary/5 ring-1 ring-primary'
            : 'border-border hover:border-primary/50'
        "
        :aria-pressed="option.key === current"
        :data-testid="`preset-${option.key}`"
        @click="emit('pick', option)"
      >
        <span class="flex items-center gap-2 text-sm font-semibold text-foreground">
          {{ option.name }}
          <span
            v-if="!option.builtIn"
            class="rounded bg-muted px-1.5 text-[11px] font-medium text-muted-foreground"
          >
            Yours
          </span>
        </span>
        <span v-if="option.description" class="text-xs leading-snug text-muted-foreground">
          {{ option.description }}
        </span>
      </button>
    </div>

    <div
      v-if="active && changed.length"
      class="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-md bg-amber-500/10 px-3.5 py-2.5 text-sm"
      data-testid="preset-changes"
    >
      <span>
        Changed from {{ active.name }}:
        <template v-for="(item, at) in changed" :key="item.id">
          <button
            type="button"
            class="font-medium text-primary hover:underline"
            @click="emit('go', item.id)"
          >
            {{ item.title }}</button
          >{{ at < changed.length - 1 ? ', ' : '.' }}
        </template>
      </span>
      <span class="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" :disabled="busy" @click="emit('reset')">
          Back to the preset
        </Button>
        <Button
          v-if="!active.builtIn"
          size="sm"
          variant="outline"
          :disabled="busy"
          data-testid="update-preset"
          @click="emit('update')"
        >
          Update {{ active.name }}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          :disabled="busy"
          data-testid="detach-preset"
          @click="emit('detach')"
        >
          Keep without a preset
        </Button>
      </span>
    </div>

    <div class="flex flex-wrap items-center gap-2">
      <Button
        v-if="!naming"
        size="sm"
        variant="outline"
        :disabled="busy"
        data-testid="save-preset"
        @click="naming = true"
      >
        Save as a new preset…
      </Button>
      <span v-if="!naming" class="text-xs text-muted-foreground">
        Optional: Save below keeps these settings for this endpoint either way.
      </span>
      <form
        v-else
        class="flex w-full flex-wrap items-end gap-2"
        data-testid="preset-form"
        @submit.prevent="submit"
      >
        <label class="flex flex-[1_1_200px] flex-col gap-1 text-xs text-muted-foreground">
          Name
          <Input v-model="name" maxlength="80" required data-testid="preset-name" />
        </label>
        <label class="flex flex-[2_1_280px] flex-col gap-1 text-xs text-muted-foreground">
          What it is for (optional)
          <Input v-model="description" maxlength="300" />
        </label>
        <span class="flex gap-2">
          <Button size="sm" type="submit" :disabled="busy || !name.trim()">Save preset</Button>
          <Button size="sm" type="button" variant="ghost" @click="cancel">Cancel</Button>
        </span>
      </form>
      <template v-if="active && !active.builtIn && !naming">
        <Button
          v-if="!confirming"
          size="sm"
          variant="ghost"
          :disabled="busy"
          @click="confirming = true"
        >
          Delete {{ active.name }}
        </Button>
        <span v-else class="flex items-center gap-2 text-sm" data-testid="delete-confirm">
          Delete {{ active.name }}? Endpoints keep their settings.
          <Button size="sm" variant="destructive" :disabled="busy" @click="remove">Delete</Button>
          <Button size="sm" variant="ghost" @click="confirming = false">Keep</Button>
        </span>
      </template>
    </div>

    <div class="flex flex-col">
      <h3 class="pt-2 pb-1 text-sm font-semibold text-foreground">This run</h3>
      <table class="w-full text-sm" data-testid="run-overview">
        <tbody>
          <tr v-for="row in rows" :key="row.id" class="border-t border-border/60">
            <th scope="row" class="w-[32%] py-2 pr-3 text-left align-top font-medium">
              {{ row.title }}
            </th>
            <td class="py-2 align-top text-muted-foreground">{{ row.summary }}</td>
            <td class="w-px py-2 pl-3 text-right align-top">
              <button
                type="button"
                class="font-medium text-primary hover:underline"
                :aria-label="`Edit ${row.title}`"
                @click="emit('go', row.id)"
              >
                Edit
              </button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <p v-if="lastRun" class="text-sm" data-testid="last-run">
      <span class="text-muted-foreground">Last run</span> ·
      {{ dayTime(utcStamp(lastRun.created_at)) }} ·
      {{ plural(lastRun.questions ?? 0, 'question') }} ·
      {{ plural(lastRun.models.length, 'model') }} ·
      <RouterLink
        :to="runLocation(lastRun.job_id)"
        class="font-medium text-primary hover:underline"
      >
        See its results
      </RouterLink>
    </p>
  </SetupStep>
</template>

<script setup lang="ts">
/**
 * The setup page's first section: presets to start from, what differs from the
 * chosen one, and a line per section with a way into it.
 */
import { computed, ref } from 'vue'

import { plural } from '@/components/benchmark/labels'
import { dayTime, utcStamp } from '@/components/benchmark/report/figures'
import { runLocation } from '@/components/benchmark/report/routing'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { BenchmarkRunSummary } from '@/api/types'
import SetupStep from './SetupStep.vue'
import type { PresetOption } from './presets'
import type { SectionId } from './setupForm'

const props = defineProps<{
  presets: PresetOption[]
  /** The chosen preset's key; '' — none. */
  current: string
  /** Sections that differ from the chosen preset. */
  changed: { id: SectionId; title: string }[]
  rows: { id: SectionId; title: string; summary: string }[]
  lastRun: BenchmarkRunSummary | null
  busy: boolean
}>()

const emit = defineEmits<{
  pick: [option: PresetOption]
  reset: []
  /** Keep the values, but no longer follow the preset. */
  detach: []
  go: [id: SectionId]
  saveAs: [preset: { name: string; description: string }]
  update: []
  remove: [option: PresetOption]
}>()

const active = computed(() => props.presets.find((p) => p.key === props.current) ?? null)

const naming = ref(false)
const confirming = ref(false)
const name = ref('')
const description = ref('')

function cancel(): void {
  naming.value = false
  name.value = ''
  description.value = ''
}

function submit(): void {
  if (!name.value.trim()) return
  emit('saveAs', { name: name.value.trim(), description: description.value.trim() })
  cancel()
}

function remove(): void {
  if (active.value) emit('remove', active.value)
  confirming.value = false
}
</script>
