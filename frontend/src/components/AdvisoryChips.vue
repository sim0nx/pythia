<script setup lang="ts">
import { mdiAlertOctagon, mdiShieldAlert } from '@mdi/js'

/** OSV advisories as chips linking to osv.dev; malicious (`MAL-*`) ones in red. */
defineProps<{ advisories: { id: string; summary: string | null; malicious: boolean }[] }>()

function url(id: string): string {
  return `https://osv.dev/vulnerability/${encodeURIComponent(id)}`
}
</script>

<template>
  <v-chip
    v-for="advisory in advisories"
    :key="advisory.id"
    size="x-small"
    :color="advisory.malicious ? 'error' : 'warning'"
    :prepend-icon="advisory.malicious ? mdiAlertOctagon : mdiShieldAlert"
    :href="url(advisory.id)"
    target="_blank"
    rel="noopener noreferrer"
    :title="advisory.summary ?? advisory.id"
    class="mr-1"
    >{{ advisory.id }}</v-chip
  >
</template>
