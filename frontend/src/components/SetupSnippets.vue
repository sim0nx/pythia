<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'

import type { Instance } from '@/api/types'
import TerminalSnippet from '@/components/TerminalSnippet.vue'

/** How to install from and publish to this index (pip, uv, twine). */
const props = defineProps<{ instance: Instance; project?: string }>()

const { t } = useI18n()
const name = computed(() => props.project ?? 'PROJECT')
const pip = computed(() => `pip install --index-url ${props.instance.index_url} ${name.value}`)
const uv = computed(() => `[[tool.uv.index]]\nname = "pythia"\nurl = "${props.instance.index_url}"\ndefault = true`)
const publish = computed(() => `uv publish --publish-url ${props.instance.upload_url} --token "$PYTHIA_TOKEN"`)
const twine = computed(() => `twine upload --repository-url ${props.instance.upload_url} -u __token__ -p "$PYTHIA_TOKEN" dist/*`)
</script>

<template>
  <div class="d-flex flex-column ga-3">
    <v-alert v-if="instance.read_mode === 'authenticated'" type="info" variant="tonal" density="compact" :text="t('home.authenticated')" />
    <terminal-snippet :title="t('home.install')" :code="pip" />
    <terminal-snippet :title="t('home.uvConfig')" :code="uv" />
    <terminal-snippet :title="t('home.publish')" :code="publish" />
    <terminal-snippet :title="t('home.twine')" :code="twine" />
  </div>
</template>
