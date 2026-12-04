import { defineStore } from 'pinia'
import { computed, ref } from 'vue'

import { api } from '@/api/client'
import type { Instance } from '@/api/types'

/** Facts about this instance (public): index and upload URLs for setup snippets, the read mode for the router. */
export const useInstanceStore = defineStore('instance', () => {
  const instance = ref<Instance | null>(null)

  /** Index pages need a session when the instance is in authenticated read mode. */
  const publicIndex = computed(() => instance.value?.read_mode !== 'authenticated')

  async function load(): Promise<Instance> {
    instance.value ??= await api.get<Instance>('/instance', { allowUnauthorized: true })
    return instance.value
  }

  return { instance, publicIndex, load }
})
