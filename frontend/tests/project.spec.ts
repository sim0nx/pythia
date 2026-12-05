import { mdiBookOpenVariant, mdiGithub, mdiHome, mdiLink } from '@mdi/js'
import { describe, expect, it } from 'vitest'

import { groupClassifiers, people, projectLinks, stringList, wheelTags, withoutExternalImages } from '@/composables/project'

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

describe('withoutExternalImages', () => {
  const origin = 'https://pythia.example.org'

  it('replaces images from other sites by their alt text and keeps own images', () => {
    const html = [
      '<p><a href="https://ci.example.com/"><img src="https://img.shields.io/badge/ci-passing-green" alt="CI"></a></p>',
      '<p><img src="//cdn.example.com/shot.png"><img src="/files/local/logo.png" alt="logo"></p>',
      '<p><img src="https://pythia.example.org/a.png" srcset="https://evil.example/b.png 2x" alt="mixed"></p>',
      '<picture><source srcset="https://cdn.example.com/dark.png"><img src="/light.png" alt="pic"></picture>',
    ].join('')
    const document = new DOMParser().parseFromString(withoutExternalImages(html, origin), 'text/html')

    expect([...document.querySelectorAll('img')].map((image) => image.getAttribute('src'))).toEqual(['/files/local/logo.png', '/light.png'])
    expect([...document.querySelectorAll('.readme-image-alt')].map((text) => text.textContent)).toEqual(['CI', 'mixed'])
    expect(document.querySelectorAll('source')).toHaveLength(0)
    expect(document.querySelector('a')?.getAttribute('href')).toBe('https://ci.example.com/')
  })

  it('keeps alt text as text, never as markup', () => {
    const out = withoutExternalImages('<img src="https://x.example/a.png" alt="&lt;b&gt;bold&lt;/b&gt;">', origin)
    expect(out).toBe('<span class="readme-image-alt">&lt;b&gt;bold&lt;/b&gt;</span>')
  })
})
