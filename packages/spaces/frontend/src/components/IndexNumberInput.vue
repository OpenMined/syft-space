<template>
  <div class="space-y-2">
    <div class="flex items-center gap-1.5">
      <Label :for="`index-${field.name}`" class="text-sm font-medium">{{ field.label }}</Label>
      <InfoTip v-if="field.description" :text="field.description" />
    </div>
    <Input
      :id="`index-${field.name}`"
      :model-value="value"
      type="number"
      :min="field.min"
      :max="field.max"
      :step="field.integer ? 1 : 'any'"
      :placeholder="placeholder"
      class="w-full"
      @update:model-value="emit('update', String($event))"
    />
    <p v-if="error" class="text-xs text-destructive">{{ error }}</p>
  </div>
</template>

<script setup lang="ts">
/** One numeric index setting; blank means the default shown as placeholder. */
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import InfoTip from '@/components/benchmark/InfoTip.vue'
import type { IndexNumberField } from '@/lib/indexSettings'

defineProps<{
  field: IndexNumberField
  value: string
  placeholder: string
  error?: string
}>()

const emit = defineEmits<{ update: [value: string] }>()
</script>
