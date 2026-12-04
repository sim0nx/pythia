import { mdiBookOpenVariant, mdiGithub, mdiHome, mdiLink } from '@mdi/js'
import { describe, expect, it } from 'vitest'

import { groupClassifiers, people, projectLinks, stringList, wheelTags } from '@/composables/project'

describe('project metadata helpers', () => {
  it('picks link icons by domain, then by label, and drops unsafe URLs', () => {
    const links = projectLinks({
      project_urls: {
        Documentation: 'https://docs.example.org/',
        Source: 'https://github.com/example/web',
        'Bug Tracker': 'javascript:alert(1)',
        Chat: 'https://chat.example.org/',
      },
      home_page: 'https://example.org/',
      download_url: 'https://github.com/example/web', // duplicate URL: dropped
    })
    expect(links.map((link) => [link.label, link.icon])).toEqual([
      ['Documentation', mdiBookOpenVariant],
      ['Source', mdiGithub],
      ['Chat', mdiLink],
      ['Homepage', mdiHome],
    ])
  })

  it('reads wheel tags and ignores sdists', () => {
    expect(wheelTags('web-1.0-py3-none-any.whl')).toEqual({ python: 'py3', abi: 'none', platform: 'any' })
    expect(wheelTags('web-1.0-1-cp313-cp313-manylinux_2_28_x86_64.whl')).toEqual({ python: 'cp313', abi: 'cp313', platform: 'manylinux_2_28_x86_64' })
    expect(wheelTags('web-1.0.tar.gz')).toBeNull()
  })

  it('groups classifiers by their top-level category', () => {
    expect(groupClassifiers(['License :: OSI Approved :: MIT License', 'Framework :: Django', 'License :: Other', 'Typing :: Typed'])).toEqual([
      ['License', ['OSI Approved :: MIT License', 'Other']],
      ['Framework', ['Django']],
      ['Typing', ['Typed']],
    ])
  })

  it('formats credits and list fields', () => {
    expect(people(undefined, ' ')).toEqual([])
    expect(stringList('web, crawler ,')).toEqual(['web', 'crawler'])
    expect(stringList(['a', 1, 'b'])).toEqual(['a', 'b'])
  })

  it('reads people from the author and maintainer fields', () => {
    // pyproject `authors = [{name, email}]` -> Author-email: Name <mail>
    expect(people(undefined, 'Ann Lee <ann@example.org>, "Doe, Jane" <jane@example.org>, bob@example.org')).toEqual([
      { name: 'Ann Lee', email: 'ann@example.org' },
      { name: 'Doe, Jane', email: 'jane@example.org' },
      { name: null, email: 'bob@example.org' },
    ])
    // legacy setup.py: author + author_email
    expect(people('Ann Lee', 'ann@example.org')).toEqual([{ name: 'Ann Lee', email: 'ann@example.org' }])
    expect(people('Ann Lee, Bob', undefined)).toEqual([
      { name: 'Ann Lee', email: null },
      { name: 'Bob', email: null },
    ])
    // a name given in both fields is shown once; invalid addresses are not linked
    expect(people('Ann Lee', 'Ann Lee <ann@example.org>')).toEqual([{ name: 'Ann Lee', email: 'ann@example.org' }])
    expect(people(undefined, 'Ann <not an address>')).toEqual([{ name: 'Ann', email: null }])
  })
})
