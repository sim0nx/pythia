<script setup lang="ts">
import { mdiMagnify, mdiRefresh } from '@mdi/js'
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { UpstreamPolicy, UpstreamProject, UpstreamSettings } from '@/api/types'
import PageHeader from '@/components/PageHeader.vue'
import { useFormat } from '@/composables/format'
import { useAuthStore } from '@/stores/auth'
import { useNotifyStore } from '@/stores/notify'

/** Upstream connection (admin), pass-through policies (policy.manage) and a look at one upstream project. */
const { t } = useI18n()
const auth = useAuthStore()
const notify = useNotifyStore()
const { dateTime } = useFormat()
const canRefresh = computed(() => auth.can('cache.manage'))

// --- connection --------------------------------------------------------------------------------------------------------
const settings = ref<UpstreamSettings>({
  enabled: false,
  url: '',
  username: null,
  has_password: false,
  proxy: null,
  timeout_seconds: 30,
  page_ttl_seconds: 600,
})
const settingsLoaded = ref(false)
const password = ref('')
const clearPassword = ref(false)
const settingsBusy = ref(false)
const settingsError = ref('')

async function saveSettings(): Promise<void> {
  const current = settings.value
  settingsBusy.value = true
  settingsError.value = ''
  try {
    settings.value = await api.put<UpstreamSettings>('/settings/upstream', {
      enabled: current.enabled,
      url: current.url,
      username: current.username || null,
      password: password.value || null,
      clear_password: clearPassword.value,
      proxy: current.proxy || null,
      timeout_seconds: Number(String(current.timeout_seconds)),
      page_ttl_seconds: Number(String(current.page_ttl_seconds)),
    })
    password.value = ''
    clearPassword.value = false
    notify.success(t('admin.upstream.saved'))
  } catch (err) {
    settingsError.value = errorMessage(err)
  } finally {
    settingsBusy.value = false
  }
}

// --- policies ----------------------------------------------------------------------------------------------------------
const policy = ref<UpstreamPolicy | null>(null)
const policyBusy = ref(false)
const policyError = ref('')

async function savePolicy(): Promise<void> {
  const current = policy.value
  if (!current) return
  policyBusy.value = true
  policyError.value = ''
  try {
    policy.value = await api.put<UpstreamPolicy>('/settings/upstream-policy', { ...current, min_age_days: Number(String(current.min_age_days)) || 0 })
    notify.success(t('admin.upstream.policySaved'))
  } catch (err) {
    policyError.value = errorMessage(err)
  } finally {
    policyBusy.value = false
  }
}

// --- inspect -----------------------------------------------------------------------------------------------------------
const lookup = ref('')
const inspected = ref<UpstreamProject | null>(null)
const inspectBusy = ref(false)
const inspectError = ref('')

async function inspect(): Promise<void> {
  const name = lookup.value.trim()
  if (!name) return
  inspectBusy.value = true
  inspectError.value = ''
  try {
    inspected.value = await api.get<UpstreamProject>(`/upstream/projects/${encodeURIComponent(name)}`)
  } catch (err) {
    inspected.value = null
    inspectError.value = errorMessage(err)
  } finally {
    inspectBusy.value = false
  }
}

async function refresh(): Promise<void> {
  if (!inspected.value) return
  try {
    await api.post(`/upstream/projects/${encodeURIComponent(inspected.value.name)}/refresh`)
    notify.success(t('admin.upstream.refreshed'))
    await inspect()
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

onMounted(async () => {
  try {
    const [loadedSettings, loadedPolicy] = await Promise.all([
      auth.can('admin') ? api.get<UpstreamSettings>('/settings/upstream') : Promise.resolve(null),
      api.get<UpstreamPolicy>('/settings/upstream-policy'),
    ])
    if (loadedSettings) {
      settings.value = loadedSettings
      settingsLoaded.value = true
    }
    policy.value = loadedPolicy
  } catch (err) {
    policyError.value = errorMessage(err)
  }
})
</script>

<template>
  <page-header :title="t('admin.upstream.title')" :subtitle="t('admin.upstream.subtitle')" />

  <v-row>
    <v-col v-if="settingsLoaded" cols="12" lg="6">
      <v-card :title="t('admin.upstream.connection')">
        <v-form @submit.prevent="saveSettings">
          <v-card-text>
            <v-alert v-if="settingsError" type="error" variant="tonal" class="mb-4" :text="settingsError" />
            <v-switch
              v-model="settings.enabled"
              color="primary"
              :label="t('admin.upstream.enabled')"
              :hint="t('admin.upstream.enabledHint')"
              persistent-hint
              class="mb-4"
            />
            <v-text-field v-model="settings.url" :label="t('admin.upstream.url')" class="mb-2" />
            <v-row dense>
              <v-col cols="12" sm="6"><v-text-field v-model="settings.username" :label="t('admin.upstream.username')" autocomplete="off" /></v-col>
              <v-col cols="12" sm="6">
                <v-text-field
                  v-model="password"
                  type="password"
                  :label="t('admin.upstream.password')"
                  :hint="settings.has_password ? t('admin.upstream.passwordSet') : ''"
                  persistent-hint
                  autocomplete="new-password"
                  :disabled="clearPassword"
                />
              </v-col>
            </v-row>
            <v-checkbox
              v-if="settings.has_password"
              v-model="clearPassword"
              :label="t('admin.upstream.clearPassword')"
              density="compact"
              hide-details
              class="mb-2"
            />
            <v-text-field v-model="settings.proxy" :label="t('admin.upstream.proxy')" placeholder="http://proxy.example.org:3128" class="mb-2" />
            <v-row dense>
              <v-col cols="12" sm="6"><v-text-field v-model="settings.timeout_seconds" type="number" min="1" :label="t('admin.upstream.timeout')" /></v-col>
              <v-col cols="12" sm="6">
                <v-text-field
                  v-model="settings.page_ttl_seconds"
                  type="number"
                  min="0"
                  :label="t('admin.upstream.ttl')"
                  :hint="t('admin.upstream.ttlHint')"
                  persistent-hint
                />
              </v-col>
            </v-row>
          </v-card-text>
          <v-card-actions>
            <v-spacer />
            <v-btn type="submit" color="primary" :loading="settingsBusy">{{ t('common.save') }}</v-btn>
          </v-card-actions>
        </v-form>
      </v-card>
    </v-col>

    <v-col cols="12" :lg="settingsLoaded ? 6 : 12">
      <v-card :title="t('admin.upstream.policy')">
        <v-form v-if="policy" @submit.prevent="savePolicy">
          <v-card-text>
            <v-alert v-if="policyError" type="error" variant="tonal" class="mb-4" :text="policyError" />
            <v-combobox
              v-model="policy.allow"
              :label="t('admin.upstream.allow')"
              :hint="t('admin.upstream.allowHint')"
              persistent-hint
              multiple
              chips
              closable-chips
              class="mb-4"
            />
            <v-combobox
              v-model="policy.deny"
              :label="t('admin.upstream.deny')"
              :hint="t('admin.upstream.denyHint')"
              persistent-hint
              multiple
              chips
              closable-chips
              class="mb-4"
            />
            <v-text-field
              v-model="policy.min_age_days"
              type="number"
              min="0"
              :label="t('admin.upstream.minAge')"
              :hint="t('admin.upstream.minAgeHint')"
              persistent-hint
              class="mb-2"
            />
            <v-switch v-model="policy.hide_malicious" color="primary" :label="t('admin.upstream.hideMalicious')" hide-details />
          </v-card-text>
          <v-card-actions>
            <v-spacer />
            <v-btn type="submit" color="primary" :loading="policyBusy">{{ t('common.save') }}</v-btn>
          </v-card-actions>
        </v-form>
        <v-card-text v-else-if="policyError"><v-alert type="error" variant="tonal" :text="policyError" /></v-card-text>
      </v-card>
    </v-col>

    <v-col cols="12">
      <v-card :title="t('admin.upstream.inspect')">
        <v-card-text>
          <v-form class="d-flex flex-wrap ga-2 align-start mb-4" @submit.prevent="inspect">
            <v-text-field v-model="lookup" :label="t('admin.upstream.inspectName')" density="compact" hide-details style="max-width: 360px" />
            <v-btn type="submit" color="primary" :prepend-icon="mdiMagnify" :loading="inspectBusy">{{ t('admin.upstream.inspectGo') }}</v-btn>
          </v-form>
          <v-alert v-if="inspectError" type="error" variant="tonal" :text="inspectError" />
          <template v-if="inspected">
            <div class="d-flex flex-wrap align-center ga-2 mb-2">
              <span class="text-h6">{{ inspected.name }}</span>
              <v-chip v-if="inspected.stale" size="small" color="warning">{{ t('admin.upstream.stale') }}</v-chip>
              <v-chip v-if="inspected.status !== 'active'" size="small" color="warning">{{ inspected.status }}</v-chip>
              <span class="text-caption text-medium-emphasis">{{ t('admin.upstream.fetched', { date: dateTime(inspected.fetched_at) }) }}</span>
              <v-spacer />
              <v-btn v-if="canRefresh" variant="tonal" size="small" :prepend-icon="mdiRefresh" @click="refresh">{{ t('admin.upstream.refresh') }}</v-btn>
            </div>
            <v-alert v-if="inspected.blocked" type="error" variant="tonal" class="mb-3" :text="t('admin.upstream.blocked', { reason: inspected.blocked })" />
            <div class="text-subtitle-2 mb-1">{{ t('admin.upstream.versions') }}</div>
            <div class="d-flex flex-wrap ga-1 mb-4">
              <v-chip
                v-for="version in inspected.versions"
                :key="version.version"
                size="small"
                class="mono"
                :color="version.advisories.length ? 'error' : version.hidden ? 'warning' : undefined"
                :title="[version.hidden ? t('admin.upstream.hidden') : '', ...version.advisories].filter(Boolean).join(', ')"
              >
                {{ version.version }}
              </v-chip>
            </div>
            <div class="text-subtitle-2 mb-1">{{ t('admin.upstream.advisories') }}</div>
            <p v-if="!inspected.advisories.length" class="text-medium-emphasis">{{ t('admin.upstream.noAdvisories') }}</p>
            <v-table v-else density="compact">
              <tbody>
                <tr v-for="advisory in inspected.advisories" :key="advisory.id">
                  <td class="mono">
                    {{ advisory.id }}
                    <v-chip v-if="advisory.malicious" size="x-small" color="error" class="ml-1">{{ t('admin.upstream.malicious') }}</v-chip>
                  </td>
                  <td>{{ advisory.summary }}</td>
                  <td class="text-caption text-medium-emphasis">{{ advisory.aliases.join(', ') }}</td>
                </tr>
              </tbody>
            </v-table>
          </template>
        </v-card-text>
      </v-card>
    </v-col>
  </v-row>
</template>
