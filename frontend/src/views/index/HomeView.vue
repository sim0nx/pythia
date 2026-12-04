<script setup lang="ts">
import { mdiMagnify, mdiPackageVariant } from '@mdi/js'
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import type { SearchResults } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import ProjectCard from '@/components/ProjectCard.vue'
import SetupSnippets from '@/components/SetupSnippets.vue'
import { useInstanceStore } from '@/stores/instance'

const { t } = useI18n()
const router = useRouter()
const instance = useInstanceStore()

const query = ref('')
const recent = ref<SearchResults | null>(null)
const error = ref('')

function search(): void {
  void router.push({ name: 'search', query: query.value.trim() ? { q: query.value.trim() } : {} })
}

onMounted(async () => {
  try {
    ;[recent.value] = await Promise.all([api.get<SearchResults>('/search', { query: { o: 'updated' } }), instance.load()])
  } catch (err) {
    error.value = errorMessage(err)
  }
})
</script>

<template>
  <section class="home-hero mb-8">
    <h1 class="text-h4 font-weight-bold mb-1">{{ t('home.title') }}</h1>
    <p class="text-medium-emphasis mb-6">{{ t('home.subtitle') }}</p>
    <v-form class="home-hero__search" @submit.prevent="search">
      <v-text-field
        v-model="query"
        :placeholder="t('home.searchPlaceholder')"
        :prepend-inner-icon="mdiMagnify"
        :aria-label="t('home.searchPlaceholder')"
        hide-details
        autofocus
        @keydown.enter.prevent="search"
      />
    </v-form>
  </section>

  <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />

  <v-row>
    <v-col cols="12" lg="7">
      <div class="d-flex align-center mb-3">
        <h2 class="text-h6">{{ t('home.recent') }}</h2>
        <v-spacer />
        <v-btn variant="text" size="small" :to="{ name: 'search', query: { o: 'updated' } }">{{ t('home.allProjects') }}</v-btn>
      </div>
      <v-skeleton-loader v-if="!recent && !error" type="list-item-two-line@4" />
      <empty-state v-else-if="recent && !recent.hits.length" :icon="mdiPackageVariant" :title="t('home.noProjects')" dense />
      <div v-else-if="recent" class="d-flex flex-column ga-2">
        <project-card
          v-for="hit in recent.hits.slice(0, 10)"
          :key="hit.normalized_name"
          :name="hit.name"
          :normalized-name="hit.normalized_name"
          :version="hit.version"
          :summary="hit.summary"
          :updated-at="hit.updated_at"
          :status="hit.status"
        />
      </div>
    </v-col>
    <v-col cols="12" lg="5">
      <h2 class="text-h6 mb-3">{{ t('home.setup') }}</h2>
      <setup-snippets v-if="instance.instance" :instance="instance.instance" />
    </v-col>
  </v-row>
</template>

<style scoped>
.home-hero__search {
  max-width: 640px;
}
</style>
