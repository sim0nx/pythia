<script setup lang="ts">
import { useI18n } from 'vue-i18n'

const { t } = useI18n()
</script>

<template>
  <v-container>
    <h1 class="text-h4 mb-4">{{ t('home.title') }}</h1>
    <p>{{ t('home.body') }}</p>
  </v-container>
</template>
