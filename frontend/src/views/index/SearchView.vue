<script setup lang="ts">
import { mdiClose, mdiMagnify, mdiPackageVariant } from '@mdi/js'
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'

import { api, errorMessage } from '@/api/client'
import type { SearchOrder, SearchResults } from '@/api/types'
import EmptyState from '@/components/EmptyState.vue'
import PageHeader from '@/components/PageHeader.vue'
import ProjectCard from '@/components/ProjectCard.vue'

// the URL is the state: /search/?q=...&c=<classifier>&o=<order>&page=N (D38)
const { t } = useI18n()
const route = useRoute()
const router = useRouter()

const ORDERS: SearchOrder[] = ['relevance', 'updated', 'name']

function list(value: unknown): string[] {
  if (Array.isArray(value)) return value.filter((item): item is string => typeof item === 'string')
  return typeof value === 'string' ? [value] : []
}

const q = computed(() => (typeof route.query.q === 'string' ? route.query.q : ''))
const filters = computed(() => list(route.query.c))
const order = computed<SearchOrder>(() => ((ORDERS as string[]).includes(String(route.query.o)) ? (route.query.o as SearchOrder) : 'relevance'))
const page = computed(() => Math.max(1, Number(route.query.page) || 1))

const text = ref(q.value)
const results = ref<SearchResults | null>(null)
const loading = ref(false)
const error = ref('')

function go(changes: { q?: string; c?: string[]; o?: SearchOrder; page?: number }): void {
  const next = { q: q.value, c: filters.value, o: order.value, page: 1, ...changes }
  void router.push({
    name: 'search',
    query: {
      ...(next.q ? { q: next.q } : {}),
      ...(next.c.length ? { c: next.c } : {}),
      ...(next.o !== 'relevance' ? { o: next.o } : {}),
      ...(next.page > 1 ? { page: String(next.page) } : {}),
    },
  })
}

function toggleFilter(classifier: string): void {
  go({ c: filters.value.includes(classifier) ? filters.value.filter((item) => item !== classifier) : [...filters.value, classifier] })
}

async function load(): Promise<void> {
  loading.value = true
  error.value = ''
  try {
    results.value = await api.get<SearchResults>('/search', { query: { q: q.value, c: filters.value, o: order.value, page: page.value } })
  } catch (err) {
    error.value = errorMessage(err)
  } finally {
    loading.value = false
  }
}

watch(
  () => route.fullPath,
  () => {
    if (route.name !== 'search') return
    text.value = q.value
    void load()
  },
  { immediate: true },
)
</script>

<template>
  <page-header :title="t('search.title')" />

  <v-form class="mb-4" @submit.prevent="go({ q: text.trim() })">
    <v-text-field
      v-model="text"
      :placeholder="t('search.placeholder')"
      :prepend-inner-icon="mdiMagnify"
      :aria-label="t('search.placeholder')"
      hide-details
      clearable
      autofocus
    />
  </v-form>

  <v-alert v-if="error" type="error" variant="tonal" class="mb-4" :text="error" />

  <v-row>
    <v-col cols="12" md="8" order="2" order-md="1">
      <div class="d-flex flex-wrap align-center ga-3 mb-3">
        <span class="text-body-2 text-medium-emphasis">{{ results ? t('search.results', results.total) : '' }}</span>
        <v-spacer />
        <v-select
          :model-value="order"
          :items="ORDERS.map((value) => ({ value, title: t(`search.orders.${value}`) }))"
          :label="t('search.order')"
          density="compact"
          hide-details
          style="max-width: 200px"
          @update:model-value="(value: SearchOrder) => go({ o: value })"
        />
      </div>
      <v-progress-linear v-if="loading" indeterminate color="primary" class="mb-2" />
      <empty-state v-if="results && !results.hits.length" :icon="mdiPackageVariant" :title="t('search.none')" dense />
      <div v-else-if="results" class="d-flex flex-column ga-2">
        <project-card
          v-for="hit in results.hits"
          :key="hit.normalized_name"
          :name="hit.name"
          :normalized-name="hit.normalized_name"
          :version="hit.version"
          :summary="hit.summary"
          :updated-at="hit.updated_at"
          :status="hit.status"
        />
      </div>
      <v-pagination
        v-if="results && results.pages > 1"
        :model-value="results.page"
        :length="results.pages"
        :total-visible="7"
        density="comfortable"
        class="mt-4"
        @update:model-value="(value: number) => go({ page: value })"
      />
    </v-col>

    <v-col cols="12" md="4" order="1" order-md="2">
      <v-card>
        <v-card-item :title="t('search.filters')">
          <template v-if="filters.length" #append>
            <v-btn variant="text" size="small" :prepend-icon="mdiClose" @click="go({ c: [] })">{{ t('search.clearFilters') }}</v-btn>
          </template>
        </v-card-item>
        <v-card-text class="pt-0">
          <div v-if="filters.length" class="d-flex flex-wrap ga-1 mb-3">
            <v-chip v-for="item in filters" :key="item" size="small" color="primary" closable @click:close="toggleFilter(item)">{{ item }}</v-chip>
          </div>
          <v-list density="compact" class="pa-0 search-facets">
            <v-list-item
              v-for="facet in results?.classifiers.filter((item) => !filters.includes(item.classifier)) ?? []"
              :key="facet.classifier"
              :title="facet.classifier"
              rounded="lg"
              @click="toggleFilter(facet.classifier)"
            >
              <template #append>
                <span class="text-caption text-medium-emphasis mono">{{ facet.count }}</span>
              </template>
            </v-list-item>
          </v-list>
        </v-card-text>
      </v-card>
    </v-col>
  </v-row>
</template>

<style scoped>
.search-facets {
  max-height: 480px;
  overflow-y: auto;
}
.search-facets :deep(.v-list-item-title) {
  font-size: 0.82rem;
  white-space: normal;
}
</style>
