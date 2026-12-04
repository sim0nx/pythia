<script setup lang="ts">
import { useI18n } from 'vue-i18n'

import type { RetentionRules } from '@/api/types'

/** The three optional retention rules as number fields; an empty field means "not set". */
const rules = defineModel<RetentionRules>({ required: true })
defineProps<{ disabled?: boolean }>()

const { t } = useI18n()

const FIELDS = [
  { key: 'keep_versions', label: 'retention.keepVersions', hint: 'retention.keepVersionsHint' },
  { key: 'unused_days', label: 'retention.unusedDays', hint: 'retention.unusedDaysHint' },
  { key: 'max_age_days', label: 'retention.maxAgeDays', hint: 'retention.maxAgeDaysHint' },
] as const

function update(key: (typeof FIELDS)[number]['key'], value: string): void {
  const number = Number(value)
  rules.value = { ...rules.value, [key]: value.trim() && Number.isInteger(number) && number > 0 ? number : null }
}
</script>

<template>
  <v-row dense>
    <v-col v-for="field in FIELDS" :key="field.key" cols="12" md="4">
      <v-text-field
        :model-value="rules[field.key] ?? ''"
        type="number"
        min="1"
        :label="t(field.label)"
        :hint="t(field.hint)"
        :placeholder="t('retention.empty')"
        persistent-hint
        persistent-placeholder
        :disabled="disabled"
        @update:model-value="(value: string) => update(field.key, String(value))"
      />
    </v-col>
  </v-row>
</template>
