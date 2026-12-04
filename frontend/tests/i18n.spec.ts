import { describe, expect, it } from 'vitest'

import { GLOBAL_PERMISSIONS } from '@/api/types'
import { i18n } from '@/i18n'

// vue-i18n reads dots as nested keys, so dotted backend names are looked up with underscores
const te = (key: string) => i18n.global.te(key)

describe('i18n labels', () => {
  it('has a label for every global permission', () => {
    for (const permission of GLOBAL_PERMISSIONS) expect(te(`permissions.${permission.replace('.', '_')}`), permission).toBe(true)
  })

  it('has labels for project states, roles and retention reasons', () => {
    for (const status of ['active', 'archived', 'quarantined', 'deprecated']) expect(te(`project.status.${status}`), status).toBe(true)
    for (const status of ['archived', 'quarantined', 'deprecated']) expect(te(`project.statusBanner.${status}`), status).toBe(true)
    for (const role of ['owner', 'maintainer']) expect(te(`project.manage.roles.${role}`), role).toBe(true)
    for (const reason of ['superseded', 'unused', 'old']) expect(te(`retention.reasons.${reason}`), reason).toBe(true)
    for (const reason of ['size', 'unused']) expect(te(`admin.cache.reasons.${reason}`), reason).toBe(true)
  })
})
