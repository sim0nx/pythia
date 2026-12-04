<script setup lang="ts">
import { mdiDelete } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'

import { api, errorMessage } from '@/api/client'
import type { MemberCandidate, Project, ProjectMember, ProjectRole, ProjectStatus, Release, ReleaseSummary } from '@/api/types'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import { useFormat } from '@/composables/format'
import { useNotifyStore } from '@/stores/notify'
import ProjectRetention from '@/views/project/ProjectRetention.vue'

/** The Manage tab (D63): releases, files, status, members, retention and deletion, as far as the viewer may. */
const props = defineProps<{ project: Project; release: Release | null; members: ProjectMember[] }>()
const emit = defineEmits<{ changed: []; deleted: [] }>()

const { t } = useI18n()
const notify = useNotifyStore()
const { date, bytes } = useFormat()

const can = (action: string): boolean => (props.project.my_actions as string[]).includes(action)
const base = computed(() => `/projects/${encodeURIComponent(props.project.normalized_name)}`)

// --- releases ----------------------------------------------------------------------------------------------------------
const releaseHeaders = computed(() => [
  { title: t('retention.columns.version'), key: 'version' },
  { title: t('retention.columns.uploaded'), key: 'created_at' },
  { title: '', key: 'actions', sortable: false, align: 'end' as const },
])
const toYank = ref<ReleaseSummary | null>(null)
const yankReason = ref('')
const yankBusy = ref(false)
const toDeleteRelease = ref<ReleaseSummary | null>(null)
const deleteReleaseOpen = computed({ get: () => toDeleteRelease.value !== null, set: (open) => !open && (toDeleteRelease.value = null) })

function openYank(release: ReleaseSummary): void {
  toYank.value = release
  yankReason.value = ''
}

async function yank(): Promise<void> {
  const release = toYank.value
  if (!release) return
  yankBusy.value = true
  try {
    await api.put(`${base.value}/releases/${encodeURIComponent(release.version)}/yank`, { reason: yankReason.value.trim() || null })
    notify.success(t('project.manage.yankedDone', { version: release.version }))
    toYank.value = null
    emit('changed')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    yankBusy.value = false
  }
}

async function unyank(release: ReleaseSummary): Promise<void> {
  try {
    await api.delete(`${base.value}/releases/${encodeURIComponent(release.version)}/yank`)
    notify.success(t('project.manage.unyankedDone', { version: release.version }))
    emit('changed')
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

async function deleteRelease(): Promise<void> {
  const release = toDeleteRelease.value
  if (!release) return
  await api.delete(`${base.value}/releases/${encodeURIComponent(release.version)}`)
  notify.success(t('project.manage.releaseDeleted', { version: release.version }))
  emit('changed')
}

// --- files of the release shown ----------------------------------------------------------------------------------------
const toDeleteFile = ref<string | null>(null)
const deleteFileOpen = computed({ get: () => toDeleteFile.value !== null, set: (open) => !open && (toDeleteFile.value = null) })

async function deleteFile(): Promise<void> {
  const filename = toDeleteFile.value
  if (!filename) return
  await api.delete(`${base.value}/files/${encodeURIComponent(filename)}`)
  notify.success(t('project.manage.fileDeleted', { file: filename }))
  emit('changed')
}

// --- status ------------------------------------------------------------------------------------------------------------
const STATUSES: ProjectStatus[] = ['active', 'archived', 'deprecated', 'quarantined']
const status = ref<ProjectStatus>(props.project.status)
const statusReason = ref(props.project.status_reason ?? '')
const statusBusy = ref(false)
watch(
  () => props.project,
  (project) => {
    status.value = project.status
    statusReason.value = project.status_reason ?? ''
  },
)

async function saveStatus(): Promise<void> {
  statusBusy.value = true
  try {
    await api.put(`${base.value}/status`, { status: status.value, reason: statusReason.value.trim() || null })
    notify.success(t('project.manage.statusSaved'))
    emit('changed')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    statusBusy.value = false
  }
}

// --- members -----------------------------------------------------------------------------------------------------------
const ROLES: ProjectRole[] = ['owner', 'maintainer']
const candidateQuery = ref('')
const candidates = ref<MemberCandidate[]>([])
const candidate = ref<MemberCandidate | null>(null)
const newRole = ref<ProjectRole>('maintainer')
const memberBusy = ref(false)
const toRemove = ref<ProjectMember | null>(null)
const removeOpen = computed({ get: () => toRemove.value !== null, set: (open) => !open && (toRemove.value = null) })
let searchTimer: ReturnType<typeof setTimeout> | undefined

watch(candidateQuery, (query) => {
  clearTimeout(searchTimer)
  if (!query || query.trim().length < 2) {
    candidates.value = []
    return
  }
  searchTimer = setTimeout(() => void findCandidates(query.trim()), 250)
})

async function findCandidates(query: string): Promise<void> {
  try {
    candidates.value = await api.get<MemberCandidate[]>(`${base.value}/member-candidates`, { query: { q: query } })
  } catch {
    candidates.value = []
  }
}

async function addMember(): Promise<void> {
  const chosen = candidate.value
  if (!chosen) return
  memberBusy.value = true
  try {
    const key = chosen.kind === 'group' ? 'group_id' : chosen.kind === 'service_account' ? 'service_account_id' : 'user_id'
    await api.post(`${base.value}/members`, { role: newRole.value, [key]: chosen.id })
    notify.success(t('project.manage.memberAdded'))
    candidate.value = null
    candidateQuery.value = ''
    emit('changed')
  } catch (err) {
    notify.error(errorMessage(err))
  } finally {
    memberBusy.value = false
  }
}

async function changeRole(member: ProjectMember, role: ProjectRole): Promise<void> {
  try {
    await api.patch(`${base.value}/members/${member.id}`, { role })
    notify.success(t('project.manage.memberSaved'))
    emit('changed')
  } catch (err) {
    notify.error(errorMessage(err))
  }
}

async function removeMember(): Promise<void> {
  const member = toRemove.value
  if (!member) return
  await api.delete(`${base.value}/members/${member.id}`)
  notify.success(t('project.manage.memberRemoved'))
  emit('changed')
}

// --- delete project ----------------------------------------------------------------------------------------------------
const deleteProjectOpen = ref(false)

async function deleteProject(): Promise<void> {
  await api.delete(base.value)
  notify.success(t('project.manage.projectDeleted', { name: props.project.name }))
  emit('deleted')
}
</script>

<template>
  <div class="d-flex flex-column ga-4">
    <v-card :title="t('project.manage.releases')">
      <v-card-text>
        <v-data-table :headers="releaseHeaders" :items="project.releases" item-value="version" density="compact" :items-per-page="10">
          <template #[`item.version`]="{ item }">
            <span class="mono">{{ item.version }}</span>
            <v-chip v-if="item.yanked" size="x-small" color="warning" class="ml-2" :title="item.yanked_reason ?? ''">{{ t('project.yanked') }}</v-chip>
          </template>
          <template #[`item.created_at`]="{ value }">{{ date(value) }}</template>
          <template #[`item.actions`]="{ item }">
            <template v-if="can('yank')">
              <v-btn v-if="item.yanked" variant="text" size="small" @click="unyank(item)">{{ t('project.manage.unyank') }}</v-btn>
              <v-btn v-else variant="text" size="small" @click="openYank(item)">{{ t('project.manage.yank') }}</v-btn>
            </template>
            <v-btn
              v-if="can('delete')"
              :icon="mdiDelete"
              variant="text"
              color="error"
              size="small"
              :aria-label="t('project.manage.deleteRelease')"
              @click="toDeleteRelease = item"
            />
          </template>
        </v-data-table>
      </v-card-text>
    </v-card>

    <v-card v-if="can('delete') && release && release.files.length" :title="`${t('project.tabs.files')} · ${release.version}`">
      <v-card-text>
        <v-table density="compact">
          <tbody>
            <tr v-for="file in release.files" :key="file.filename">
              <td class="mono text-body-2">{{ file.filename }}</td>
              <td class="text-end text-medium-emphasis">{{ bytes(file.size) }}</td>
              <td class="text-end">
                <v-btn
                  :icon="mdiDelete"
                  variant="text"
                  color="error"
                  size="small"
                  :aria-label="t('project.manage.deleteFile')"
                  @click="toDeleteFile = file.filename"
                />
              </td>
            </tr>
          </tbody>
        </v-table>
      </v-card-text>
    </v-card>

    <v-card v-if="can('status')" :title="t('project.manage.statusTitle')">
      <v-card-text>
        <v-radio-group v-model="status" hide-details class="mb-3">
          <v-radio v-for="value in STATUSES" :key="value" :value="value">
            <template #label>
              <span
                ><strong>{{ t(`project.status.${value}`) }}</strong>
                <span class="text-medium-emphasis">— {{ t(`project.manage.statusHelp.${value}`) }}</span></span
              >
            </template>
          </v-radio>
        </v-radio-group>
        <v-text-field v-model="statusReason" :label="t('project.manage.statusReason')" maxlength="500" :disabled="status === 'active'" />
        <v-btn color="primary" :loading="statusBusy" @click="saveStatus">{{ t('common.save') }}</v-btn>
      </v-card-text>
    </v-card>

    <v-card v-if="can('members')" :title="t('project.manage.members')">
      <v-card-text>
        <p class="text-body-2 text-medium-emphasis mb-3">{{ t('project.manage.membersIntro') }}</p>
        <v-table v-if="members.length" density="compact" class="mb-4">
          <tbody>
            <tr v-for="member in members" :key="member.id">
              <td>{{ member.label }}</td>
              <td class="text-medium-emphasis">{{ t(`project.manage.kinds.${member.kind}`) }}</td>
              <td style="width: 180px">
                <v-select
                  :model-value="member.role"
                  :items="ROLES.map((value) => ({ value, title: t(`project.manage.roles.${value}`) }))"
                  density="compact"
                  hide-details
                  :aria-label="t('project.manage.role')"
                  @update:model-value="(value: ProjectRole) => changeRole(member, value)"
                />
              </td>
              <td class="text-end">
                <v-btn :icon="mdiDelete" variant="text" color="error" size="small" :aria-label="t('common.remove')" @click="toRemove = member" />
              </td>
            </tr>
          </tbody>
        </v-table>
        <p v-else class="text-medium-emphasis mb-4">{{ t('project.manage.noMembers') }}</p>
        <v-form class="d-flex flex-wrap ga-2 align-start" @submit.prevent="addMember">
          <v-autocomplete
            v-model="candidate"
            v-model:search="candidateQuery"
            :items="candidates"
            :item-title="(item: MemberCandidate) => `${item.label} (${t(`project.manage.kinds.${item.kind}`)})`"
            return-object
            no-filter
            :label="t('project.manage.memberSearch')"
            :hint="t('project.manage.memberSearchHint')"
            persistent-hint
            density="compact"
            style="min-width: 320px"
          />
          <v-select
            v-model="newRole"
            :items="ROLES.map((value) => ({ value, title: t(`project.manage.roles.${value}`) }))"
            :label="t('project.manage.role')"
            density="compact"
            style="max-width: 180px"
          />
          <v-btn type="submit" color="primary" :loading="memberBusy" :disabled="!candidate">{{ t('project.manage.addMember') }}</v-btn>
        </v-form>
      </v-card-text>
    </v-card>

    <v-card v-if="can('delete')" :title="t('project.manage.retention')">
      <v-card-text>
        <project-retention :project="project.normalized_name" @changed="emit('changed')" />
      </v-card-text>
    </v-card>

    <v-card v-if="can('delete')" :title="t('project.manage.danger')" class="border-error">
      <v-card-text>
        <p class="text-body-2 mb-3">{{ t('project.manage.deleteProjectText', { name: project.name }) }}</p>
        <v-btn color="error" @click="deleteProjectOpen = true">{{ t('project.manage.deleteProject') }}</v-btn>
      </v-card-text>
    </v-card>
  </div>

  <v-dialog :model-value="toYank !== null" max-width="520" @update:model-value="(open) => !open && (toYank = null)">
    <v-card :title="t('project.manage.yankTitle', { version: toYank?.version ?? '' })">
      <v-form @submit.prevent="yank">
        <v-card-text>
          <p class="text-body-2 mb-4">{{ t('project.manage.yankText') }}</p>
          <v-text-field v-model="yankReason" :label="t('project.manage.yankReason')" maxlength="500" autofocus />
        </v-card-text>
        <v-card-actions>
          <v-spacer />
          <v-btn variant="text" @click="toYank = null">{{ t('common.cancel') }}</v-btn>
          <v-btn type="submit" color="warning" :loading="yankBusy">{{ t('project.manage.yank') }}</v-btn>
        </v-card-actions>
      </v-form>
    </v-card>
  </v-dialog>

  <confirm-dialog
    v-model="deleteReleaseOpen"
    :title="t('project.manage.deleteRelease')"
    :text="t('project.manage.deleteReleaseText', { project: project.name, version: toDeleteRelease?.version ?? '' })"
    :confirm-label="t('common.delete')"
    color="error"
    :action="deleteRelease"
  />
  <confirm-dialog
    v-model="deleteFileOpen"
    :title="t('project.manage.deleteFile')"
    :text="t('project.manage.deleteFileText', { file: toDeleteFile ?? '' })"
    :confirm-label="t('common.delete')"
    color="error"
    :action="deleteFile"
  />
  <confirm-dialog
    v-model="removeOpen"
    :title="t('common.remove')"
    :text="t('project.manage.removeMemberText', { label: toRemove?.label ?? '', project: project.name })"
    :confirm-label="t('common.remove')"
    color="error"
    :action="removeMember"
  />
  <confirm-dialog
    v-model="deleteProjectOpen"
    :title="t('project.manage.deleteProject')"
    :text="t('project.manage.deleteProjectText', { name: project.name })"
    :typed="project.normalized_name"
    :typed-label="t('project.manage.deleteProjectConfirm', { name: project.normalized_name })"
    :confirm-label="t('common.delete')"
    color="error"
    :action="deleteProject"
  />
</template>
