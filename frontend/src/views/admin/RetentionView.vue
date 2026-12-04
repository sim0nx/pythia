<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { RetentionResult, RetentionRules } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import PageHeader from '@/components/PageHeader.vue'
import RetentionPreview from '@/components/RetentionPreview.vue'
import RetentionRulesFields from '@/components/RetentionRulesFields.vue'
import { useFormat } from '@/composables/format'
import { useNotifyStore } from '@/stores/notify'

/** Global default retention rules (D58, D60) with a preview and run-now over every project. */
const { t } = useI18n()
const notify = useNotifyStore()
const { bytes } = useFormat()

const stored = ref<RetentionRules | null>(null)
const rules = ref<RetentionRules>({})
const preview = ref<RetentionResult | null>(null)
const previewOfDraft = ref(false)
const busy = ref(false)
const error = ref('')
const runOpen = ref(false)

const dirty = computed(() => stored.value !== null && JSON.stringify(rules.value) !== JSON.stringify(stored.value))

async function load(): Promise<void> {
  try {
    stored.value = await api.get<RetentionRules>('/settings/retention')
    rules.value = { ...stored.value }
  } catch (err) {
    error.value = errorMessage(err)
  }
}

async function save(): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    stored.value = await api.put<RetentionRules>('/settings/retention', rules.value)
    rules.value = { ...stored.value }
    preview.value = null
    notify.success(t('retention.saved'))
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
    preview.value = await api.post<RetentionResult>('/retention/preview', dirty.value ? rules.value : undefined)
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    busy.value = false
  }
}

async function run(): Promise<void> {
  const result = await api.post<RetentionResult>('/retention/run')
  notify.success(t('retention.runDone', { count: result.releases.length, size: bytes(result.bytes) }))
  preview.value = null
}

onMounted(load)
</script>

<template>
  <page-header :title="t('admin.retention.title')" :subtitle="t('admin.retention.subtitle')" />
  <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />
  <v-card>
    <v-card-text>
      <p class="text-body-2 text-medium-emphasis mb-4">{{ t('retention.intro') }}</p>
      <retention-rules-fields v-model="rules" class="mb-2" />
      <div class="d-flex flex-wrap ga-2 my-4">
        <v-btn color="primary" :loading="busy" :disabled="!dirty" @click="save">{{ t('common.save') }}</v-btn>
        <v-btn variant="tonal" :loading="busy" @click="runPreview">{{ t('retention.preview') }}</v-btn>
        <v-btn variant="tonal" color="error" :disabled="dirty || !preview || previewOfDraft || !preview.releases.length" @click="runOpen = true">{{
          t('retention.run')
        }}</v-btn>
      </div>
      <p class="text-caption text-medium-emphasis mb-2">{{ dirty ? t('retention.unsavedRun') : t('retention.runHint') }}</p>
      <template v-if="preview">
        <div class="text-subtitle-2 mb-2">{{ previewOfDraft ? t('retention.previewDraft') : t('retention.previewSaved') }}</div>
        <retention-preview :result="preview" show-project />
      </template>
    </v-card-text>
  </v-card>

  <confirm-dialog
    v-model="runOpen"
    :title="t('retention.runTitle')"
    :text="t('retention.runText', { count: preview?.releases.length ?? 0 })"
    :confirm-label="t('retention.run')"
    color="error"
    :action="run"
  />
</template>
