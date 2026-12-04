<script setup lang="ts">
import { mdiDownload } from '@mdi/js'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { DistFile } from '@/api/types'
import CopyField from '@/components/CopyField.vue'
import { useFormat } from '@/composables/format'
import { wheelTags } from '@/composables/project'

/** The files of a release: source distribution and wheels, each with its details and hashes. */
const props = defineProps<{ files: DistFile[] }>()

const { t } = useI18n()
const { bytes, dateTime } = useFormat()

const sdists = computed(() => props.files.filter((file) => file.packagetype === 'sdist'))
const wheels = computed(() => props.files.filter((file) => file.packagetype !== 'sdist'))
const groups = computed(() =>
  [
    { title: t('project.files.sdist'), files: sdists.value.map((file) => ({ file, tags: null })) },
    { title: t('project.files.wheels'), files: wheels.value.map((file) => ({ file, tags: wheelTags(file.filename) })) },
  ].filter((group) => group.files.length),
)
</script>

<template>
  <p v-if="!files.length" class="text-medium-emphasis">{{ t('project.files.none') }}</p>
  <div v-for="group in groups" :key="group.title" class="mb-6">
    <h3 class="text-subtitle-1 font-weight-medium mb-2">{{ group.title }}</h3>
    <v-expansion-panels variant="accordion" multiple>
      <v-expansion-panel v-for="{ file, tags } in group.files" :key="file.filename">
        <v-expansion-panel-title>
          <div class="d-flex flex-wrap align-center ga-3 w-100">
            <span class="mono text-body-2 file-name">{{ file.filename }}</span>
            <v-spacer />
            <span class="text-caption text-medium-emphasis">{{ bytes(file.size) }}</span>
            <span class="text-caption text-medium-emphasis">{{ t('project.files.uploaded', { date: dateTime(file.uploaded_at) }) }}</span>
            <v-chip v-if="tags" size="x-small" class="mono">{{ tags.python }}</v-chip>
            <v-chip v-if="tags && tags.abi !== 'none'" size="x-small" class="mono">{{ tags.abi }}</v-chip>
            <v-chip v-if="tags && tags.platform !== 'any'" size="x-small" class="mono">{{ tags.platform }}</v-chip>
          </div>
        </v-expansion-panel-title>
        <v-expansion-panel-text>
          <v-table density="compact" class="mb-3">
            <tbody>
              <tr>
                <th class="details-label">{{ t('project.files.size') }}</th>
                <td>{{ bytes(file.size) }}</td>
              </tr>
              <tr v-if="file.requires_python">
                <th class="details-label">Requires-Python</th>
                <td class="mono">{{ file.requires_python }}</td>
              </tr>
              <tr v-if="file.uploaded_by">
                <th class="details-label">{{ t('project.files.uploadedBy') }}</th>
                <td>{{ file.uploaded_by }}</td>
              </tr>
              <tr v-if="file.uploaded_via">
                <th class="details-label">{{ t('project.files.uploadedVia') }}</th>
                <td class="mono text-caption">{{ file.uploaded_via }}</td>
              </tr>
            </tbody>
          </v-table>
          <div class="text-subtitle-2 mb-2">{{ t('project.files.hashes') }}</div>
          <copy-field :value="file.sha256" label="SHA256" class="mb-2" />
          <copy-field :value="file.blake2b_256" label="BLAKE2b-256" class="mb-3" />
          <v-btn :href="file.url" :prepend-icon="mdiDownload" variant="tonal" size="small">{{ t('project.files.url') }}</v-btn>
        </v-expansion-panel-text>
      </v-expansion-panel>
    </v-expansion-panels>
  </div>
</template>

<style scoped>
.file-name {
  word-break: break-all;
}
.details-label {
  width: 180px;
  font-weight: 500;
}
</style>
