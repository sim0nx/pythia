<script setup lang="ts">
import { useI18n } from 'vue-i18n'

const days = defineModel<number>({ required: true })
const { t } = useI18n()
</script>

<template>
  <v-btn-toggle v-model="days" mandatory divided density="compact" variant="outlined" :aria-label="t('stats.period')">
    <v-btn v-for="value in [7, 30, 90, 365]" :key="value" :value="value" size="small">{{ t('stats.days', { n: value }) }}</v-btn>
  </v-btn-toggle>
</template>
