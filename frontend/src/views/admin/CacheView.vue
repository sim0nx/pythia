<script setup lang="ts">
import { mdiDatabase, mdiDelete, mdiPin, mdiPinOff } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { CacheOverview, CacheProject, EvictionResult, EvictionRules, PurgeResult } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import EmptyState from '@/components/EmptyState.vue'
import PageHeader from '@/components/PageHeader.vue'
import StatTile from '@/components/StatTile.vue'
import { useFormat } from '@/composables/format'
import { useNotifyStore } from '@/stores/notify'

/** The upstream cache (D5): cached projects, pins, purge; eviction rules with preview and run-now. */
const { t } = useI18n()
const notify = useNotifyStore()
const { bytes, date, dateTime, number } = useFormat()

const overview = ref<CacheOverview | null>(null)
const filter = ref('')
const loading = ref(false)

const headers = computed(() => [
  { title: t('admin.cache.columns.name'), key: 'name' },
  { title: t('admin.cache.columns.files'), key: 'files', align: 'end' as const },
  { title: t('admin.cache.columns.size'), key: 'bytes', align: 'end' as const },
  { title: t('admin.cache.columns.lastDownload'), key: 'last_download_at' },
  { title: t('admin.cache.columns.lastRequested'), key: 'last_requested_at' },
  { title: '', key: 'actions', sortable: false, align: 'end' as const },
])

async function load(): Promise<void> {
  loading.value = true
  try {
    // keep a draft the user is editing; otherwise show the stored rules
    const keepDraft = rulesDirty.value
    overview.value = await api.get<CacheOverview>('/cache')
    if (!keepDraft) rules.value = { ...overview.value.rules }
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    loading.value = false
  }
}
onMounted(load)

async function setPin(project: CacheProject, pinned: boolean): Promise<void> {
  try {
    await api.put(`/cache/projects/${encodeURIComponent(project.name)}/pin`, { pinned })
    project.pinned = pinned
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

const toPurge = ref<CacheProject | null>(null)
const purgeOpen = computed({ get: () => toPurge.value !== null, set: (open) => !open && (toPurge.value = null) })

async function purge(): Promise<void> {
  if (!toPurge.value) return
  const result = await api.delete<PurgeResult>(`/cache/projects/${encodeURIComponent(toPurge.value.name)}`)
  notify.success(t('admin.cache.purged', { n: result.files }))
  await load()
}

// --- eviction ----------------------------------------------------------------------------------------------------------
const rules = ref<EvictionRules>({})
const rulesDirty = computed(() => overview.value !== null && JSON.stringify(rules.value) !== JSON.stringify(overview.value.rules))
const preview = ref<EvictionResult | null>(null)
const busy = ref(false)
const runOpen = ref(false)

function setRule(key: keyof EvictionRules, value: string): void {
  const parsed = Number(value)
  rules.value = { ...rules.value, [key]: value.trim() && Number.isInteger(parsed) && parsed > 0 ? parsed : null }
}

async function saveRules(): Promise<void> {
  busy.value = true
  try {
    await api.put<EvictionRules>('/settings/cache-eviction', rules.value)
    notify.success(t('admin.cache.saved'))
    preview.value = null
    await load()
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    busy.value = false
  }
}

async function runPreview(): Promise<void> {
  busy.value = true
  try {
    preview.value = await api.post<EvictionResult>('/cache/eviction/preview', rulesDirty.value ? rules.value : undefined)
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    busy.value = false
  }
}

async function run(): Promise<void> {
  const result = await api.post<EvictionResult>('/cache/eviction/run')
  notify.success(t('admin.cache.runDone', { count: result.files.length, size: bytes(result.bytes) }))
  preview.value = null
  await load()
}

const previewHeaders = computed(() => [
  { title: t('admin.cache.columns.file'), key: 'filename' },
  { title: t('admin.cache.columns.name'), key: 'project' },
  { title: t('admin.cache.columns.size'), key: 'size', align: 'end' as const },
  { title: t('admin.cache.columns.cached'), key: 'cached_at' },
  { title: t('admin.cache.columns.lastDownload'), key: 'last_download_at' },
  { title: t('admin.cache.columns.reasons'), key: 'reasons', sortable: false },
])
</script>

<template>
  <page-header :title="t('admin.cache.title')" :subtitle="t('admin.cache.subtitle')" />

  <v-row v-if="overview" class="mb-2">
    <v-col cols="12" sm="4"><stat-tile :label="t('admin.cache.files')" :value="number(overview.files)" :icon="mdiDatabase" /></v-col>
    <v-col cols="12" sm="4"><stat-tile :label="t('admin.cache.size')" :value="bytes(overview.bytes)" :icon="mdiDatabase" /></v-col>
    <v-col cols="12" sm="4"><stat-tile :label="t('admin.cache.projects')" :value="number(overview.projects.length)" :icon="mdiDatabase" /></v-col>
  </v-row>

  <v-card class="mb-4">
    <v-card-item :title="t('admin.cache.projects')">
      <template #append>
        <v-text-field v-model="filter" :label="t('admin.cache.search')" density="compact" hide-details clearable style="min-width: 240px" />
      </template>
    </v-card-item>
    <empty-state v-if="overview && !overview.projects.length" :icon="mdiDatabase" :title="t('admin.cache.none')" dense />
    <v-data-table
      v-else
      :headers="headers"
      :items="overview?.projects ?? []"
      :loading="loading"
      :search="filter ?? ''"
      item-value="name"
      :sort-by="[{ key: 'bytes', order: 'desc' }]"
    >
      <template #[`item.name`]="{ item }">
        <span class="mono">{{ item.name }}</span>
        <v-chip v-if="item.pinned" size="x-small" color="primary" class="ml-2">{{ t('admin.cache.pinned') }}</v-chip>
        <v-chip v-if="!item.found" size="x-small" class="ml-2">{{ t('admin.cache.notFound') }}</v-chip>
      </template>
      <template #[`item.bytes`]="{ value }">{{ bytes(value) }}</template>
      <template #[`item.last_download_at`]="{ value }">{{ dateTime(value) }}</template>
      <template #[`item.last_requested_at`]="{ value }">{{ dateTime(value) }}</template>
      <template #[`item.actions`]="{ item }">
        <v-btn
          :icon="item.pinned ? mdiPinOff : mdiPin"
          variant="text"
          size="small"
          :aria-label="item.pinned ? t('admin.cache.unpin') : t('admin.cache.pin')"
          :title="item.pinned ? t('admin.cache.unpin') : t('admin.cache.pinHint')"
          @click="setPin(item, !item.pinned)"
        />
        <v-btn
          :icon="mdiDelete"
          variant="text"
          color="error"
          size="small"
          :aria-label="t('admin.cache.purge')"
          :disabled="!item.files"
          @click="toPurge = item"
        />
      </template>
    </v-data-table>
  </v-card>

  <v-card :title="t('admin.cache.rules')">
    <v-card-text>
      <p class="text-body-2 text-medium-emphasis mb-4">{{ t('admin.cache.rulesIntro') }}</p>
      <v-row dense>
        <v-col cols="12" md="6">
          <v-text-field
            :model-value="rules.max_size_mb ?? ''"
            type="number"
            min="1"
            :label="t('admin.cache.maxSize')"
            :hint="t('admin.cache.maxSizeHint')"
            :placeholder="t('retention.empty')"
            persistent-hint
            persistent-placeholder
            @update:model-value="(value: string) => setRule('max_size_mb', value)"
          />
        </v-col>
        <v-col cols="12" md="6">
          <v-text-field
            :model-value="rules.unused_days ?? ''"
            type="number"
            min="1"
            :label="t('admin.cache.unusedDays')"
            :placeholder="t('retention.empty')"
            persistent-placeholder
            @update:model-value="(value: string) => setRule('unused_days', value)"
          />
        </v-col>
      </v-row>
      <div class="d-flex flex-wrap ga-2 my-4">
        <v-btn color="primary" :loading="busy" :disabled="!rulesDirty" @click="saveRules">{{ t('common.save') }}</v-btn>
        <v-btn variant="tonal" :loading="busy" @click="runPreview">{{ t('admin.cache.preview') }}</v-btn>
        <v-btn variant="tonal" color="error" :disabled="rulesDirty || !preview?.files.length" @click="runOpen = true">{{ t('admin.cache.run') }}</v-btn>
      </div>
      <p class="text-caption text-medium-emphasis mb-2">{{ rulesDirty ? t('retention.unsavedRun') : t('admin.cache.runHint') }}</p>
      <template v-if="preview">
        <p v-if="!preview.files.length" class="text-medium-emphasis">{{ t('admin.cache.nothing') }}</p>
        <template v-else>
          <p class="text-body-2 mb-2">{{ t('admin.cache.previewSummary', { count: preview.files.length, size: bytes(preview.bytes) }) }}</p>
          <v-data-table :headers="previewHeaders" :items="preview.files" density="compact" :items-per-page="10">
            <template #[`item.filename`]="{ value }"
              ><span class="mono text-body-2">{{ value }}</span></template
            >
            <template #[`item.size`]="{ value }">{{ bytes(value) }}</template>
            <template #[`item.cached_at`]="{ value }">{{ date(value) }}</template>
            <template #[`item.last_download_at`]="{ value }">{{ date(value) }}</template>
            <template #[`item.reasons`]="{ value }">
              <v-chip v-for="reason in value" :key="reason" size="x-small" class="mr-1">{{ t(`admin.cache.reasons.${reason}`) }}</v-chip>
            </template>
          </v-data-table>
        </template>
      </template>
    </v-card-text>
  </v-card>

  <confirm-dialog
    v-model="purgeOpen"
    :title="t('admin.cache.purge')"
    :text="t('admin.cache.purgeText', { n: toPurge?.files ?? 0, name: toPurge?.name ?? '' })"
    :confirm-label="t('admin.cache.purge')"
    color="error"
    :action="purge"
  />
  <confirm-dialog
    v-model="runOpen"
    :title="t('admin.cache.run')"
    :text="t('admin.cache.runText', { count: preview?.files.length ?? 0 })"
    :confirm-label="t('admin.cache.run')"
    color="error"
    :action="run"
  />
</template>
