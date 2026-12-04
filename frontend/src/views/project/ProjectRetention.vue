<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { ProjectRetention, RetentionMode, RetentionResult, RetentionRules } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import RetentionPreview from '@/components/RetentionPreview.vue'
import RetentionRulesFields from '@/components/RetentionRulesFields.vue'
import { useFormat } from '@/composables/format'
import { useNotifyStore } from '@/stores/notify'

/** Retention of one project (owners): global default, own rules or off; preview and run (D58, D59). */
const props = defineProps<{ project: string }>()
const emit = defineEmits<{ changed: [] }>()

const { t } = useI18n()
const notify = useNotifyStore()
const { bytes } = useFormat()

const MODES: RetentionMode[] = ['default', 'custom', 'off']
const stored = ref<ProjectRetention | null>(null)
const mode = ref<RetentionMode>('default')
const rules = ref<RetentionRules>({})
const preview = ref<RetentionResult | null>(null)
const previewOfDraft = ref(false)
const busy = ref(false)
const error = ref('')
const runOpen = ref(false)

const path = computed(() => `/projects/${encodeURIComponent(props.project)}/retention`)
const dirty = computed(() => stored.value !== null && (mode.value !== stored.value.mode || JSON.stringify(rules.value) !== JSON.stringify(stored.value.rules)))
const body = computed(() => ({ mode: mode.value, rules: rules.value }))

function describe(value: RetentionRules): string {
  const parts = [
    value.keep_versions ? `${t('retention.keepVersions')}: ${String(value.keep_versions)}` : '',
    value.unused_days ? `${t('retention.unusedDays')}: ${String(value.unused_days)}` : '',
    value.max_age_days ? `${t('retention.maxAgeDays')}: ${String(value.max_age_days)}` : '',
  ].filter(Boolean)
  return parts.length ? parts.join(' · ') : t('retention.noRules')
}

async function load(): Promise<void> {
  try {
    stored.value = await api.get<ProjectRetention>(path.value)
    mode.value = stored.value.mode
    rules.value = { ...stored.value.rules }
    preview.value = null
  } catch (err) {
    error.value = errorMessage(err)
  }
}

async function save(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    stored.value = await api.put<ProjectRetention>(path.value, body.value)
    notify.success(t('retention.saved'))
    preview.value = null
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function runPreview(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    previewOfDraft.value = dirty.value
    preview.value = await api.post<RetentionResult>(`${path.value}/preview`, dirty.value ? body.value : undefined)
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function run(): Promise<void> {
  const result = await api.post<RetentionResult>(`${path.value}/run`)
  notify.success(t('retention.runDone', { count: result.releases.length, size: bytes(result.bytes) }))
  preview.value = null
  emit('changed')
}

onMounted(load)
</script>

<template>
  <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
  <p class="text-body-2 text-medium-emphasis mb-4">{{ t('retention.intro') }}</p>
  <template v-if="stored">
    <v-radio-group v-model="mode" :label="t('retention.mode')" inline hide-details class="mb-2">
      <v-radio v-for="value in MODES" :key="value" :value="value" :label="t(`retention.modes.${value}`)" />
    </v-radio-group>
    <p v-if="mode === 'default'" class="text-body-2 mb-4">{{ t('retention.defaults') }}: {{ describe(stored.defaults) }}</p>
    <retention-rules-fields v-if="mode === 'custom'" v-model="rules" class="mb-2" />
    <div class="d-flex flex-wrap ga-2 mb-4">
      <v-btn color="primary" :loading="busy" :disabled="!dirty" @click="save">{{ t('common.save') }}</v-btn>
      <v-btn variant="tonal" :loading="busy" @click="runPreview">{{ t('retention.preview') }}</v-btn>
      <v-btn variant="tonal" color="error" :disabled="dirty || !preview || previewOfDraft || !preview.releases.length" @click="runOpen = true">{{
        t('retention.run')
      }}</v-btn>
    </div>
    <p v-if="dirty" class="text-caption text-medium-emphasis mb-2">{{ t('retention.unsavedRun') }}</p>
    <template v-if="preview">
      <div class="text-subtitle-2 mb-2">{{ previewOfDraft ? t('retention.previewDraft') : t('retention.previewSaved') }}</div>
      <retention-preview :result="preview" />
    </template>
  </template>

  <confirm-dialog
    v-model="runOpen"
    :title="t('retention.runTitle')"
    :text="t('retention.runText', { count: preview?.releases.length ?? 0 })"
    :confirm-label="t('retention.run')"
    color="error"
    :action="run"
  />
</template>
