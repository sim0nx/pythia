import { mdiBookOpenVariant, mdiBug, mdiDownload, mdiGithub, mdiGitlab, mdiHandHeart, mdiHome, mdiLink, mdiScriptText, mdiSourceRepository } from '@mdi/js'

/** A project link from the core metadata, with an icon chosen as pypi.org does: by label, then by domain. */
export interface ProjectLink {
  label: string
  url: string
  icon: string
}

// labels are compared without case, spaces and punctuation ("Bug Tracker" = "bugtracker")
const LABEL_ICONS: [string[], string][] = [
  [['homepage', 'home'], mdiHome],
  [['source', 'repository', 'sourcecode', 'github', 'gitlab', 'code'], mdiSourceRepository],
  [['documentation', 'docs'], mdiBookOpenVariant],
  [['changelog', 'changes', 'releasenotes', 'news', 'whatsnew', 'history'], mdiScriptText],
  [['issues', 'bugs', 'issue', 'tracker', 'issuetracker', 'bugtracker'], mdiBug],
  [['funding', 'donate', 'donation', 'sponsor'], mdiHandHeart],
  [['download'], mdiDownload],
]

const DOMAIN_ICONS: [RegExp, string][] = [
  [/(^|\.)github\.com$/, mdiGithub],
  [/(^|\.)gitlab\.com$/, mdiGitlab],
]

function iconFor(label: string, url: string): string {
  let host = ''
  try {
    host = new URL(url).hostname
  } catch {
    // not a URL: the label decides
  }
  for (const [pattern, icon] of DOMAIN_ICONS) if (pattern.test(host)) return icon
  const key = label.toLowerCase().replace(/[^a-z0-9]/g, '')
  for (const [labels, icon] of LABEL_ICONS) if (labels.includes(key)) return icon
  return mdiLink
}

/** Only http(s) links are shown: anything else (javascript:, data:) is dropped. */
function safe(url: unknown): url is string {
  return typeof url === 'string' && /^https?:\/\//i.test(url)
}

/** Links from `Project-URL`, `Home-page` and `Download-URL`, in that order, without duplicate URLs. */
export function projectLinks(meta: Record<string, unknown>): ProjectLink[] {
  const result: ProjectLink[] = []
  const seen = new Set<string>()
  const add = (label: string, url: unknown): void => {
    if (!safe(url) || seen.has(url)) return
    seen.add(url)
    result.push({ label, url, icon: iconFor(label, url) })
  }
  const urls = meta.project_urls
  if (urls && typeof urls === 'object') for (const [label, url] of Object.entries(urls as Record<string, unknown>)) add(label, url)
  add('Homepage', meta.home_page)
  add('Download', meta.download_url)
  return result
}

/** Interpreter, ABI and platform tags of a wheel filename (`name-1.0-py3-none-any.whl`), null for an sdist. */
export function wheelTags(filename: string): { python: string; abi: string; platform: string } | null {
  if (!filename.endsWith('.whl')) return null
  const parts = filename.slice(0, -4).split('-')
  if (parts.length < 5) return null
  const [python, abi, platform] = parts.slice(-3) as [string, string, string]
  return { python, abi, platform }
}

/** Classifiers grouped by their top-level category ("License :: OSI Approved :: MIT" -> License). */
export function groupClassifiers(classifiers: string[]): [string, string[]][] {
  const groups = new Map<string, string[]>()
  for (const item of classifiers) {
    const [top = item, ...rest] = item.split(' :: ')
    const list = groups.get(top) ?? []
    list.push(rest.join(' :: ') || top)
    groups.set(top, list)
  }
  return [...groups.entries()]
}

/** A person from the core metadata's author or maintainer fields: a name and/or an e-mail address. */
export interface Person {
  name: string | null
  email: string | null
}

/** Splits at commas outside quotes and angle brackets (`"Doe, Jane" <jane@x.org>, bob@x.org`). */
function splitAddresses(value: string): string[] {
  const parts: string[] = []
  let current = ''
  let quoted = false
  let angle = false
  for (const char of value) {
    if (char === '"') quoted = !quoted
    else if (char === '<' && !quoted) angle = true
    else if (char === '>' && !quoted) angle = false
    if (char === ',' && !quoted && !angle) {
      parts.push(current)
      current = ''
    } else current += char
  }
  parts.push(current)
  return parts.map((part) => part.trim()).filter(Boolean)
}

const ADDRESS = /^[^\s@<>]+@[^\s@<>]+$/

/** One `Name <mail>`, `<mail>`, `mail` or `Name` entry. */
function parsePerson(entry: string): Person {
  const match = /^(.*?)\s*<([^<>]*)>$/.exec(entry)
  if (match) {
    const name = (match[1] ?? '')
      .trim()
      .replace(/^"(.*)"$/, '$1')
      .trim()
    const email = (match[2] ?? '').trim()
    return { name: name || null, email: ADDRESS.test(email) ? email : null }
  }
  return ADDRESS.test(entry) ? { name: null, email: entry } : { name: entry.replace(/^"(.*)"$/, '$1'), email: null }
}

/**
 * People from `Author`/`Author-email` (or the maintainer fields), as pypi.org shows them: names, linked to their
 * address when there is one. A single name with a single bare address belongs together.
 */
export function people(name: unknown, email: unknown): Person[] {
  const fromEmail = typeof email === 'string' ? splitAddresses(email).map(parsePerson) : []
  const names = typeof name === 'string' ? splitAddresses(name).filter((item) => !ADDRESS.test(item)) : []
  const only = fromEmail[0]
  if (names.length === 1 && fromEmail.length === 1 && only && only.name === null) return [{ name: names[0] ?? null, email: only.email }]
  const known = new Set(fromEmail.map((person) => person.name?.toLowerCase()).filter(Boolean))
  const result = [...fromEmail]
  for (const item of names) if (!known.has(item.toLowerCase())) result.push({ name: item, email: null })
  return result.filter((person) => person.name ?? person.email)
}

/** A list field of the core metadata as strings (keywords may also be one comma-separated string). */
export function stringList(value: unknown): string[] {
  if (Array.isArray(value)) return value.filter((item): item is string => typeof item === 'string')
  if (typeof value === 'string')
    return value
      .split(',')
      .map((item) => item.trim())
      .filter(Boolean)
  return []
}

function urlsOf(element: Element): string[] {
  const srcset = (element.getAttribute('srcset') ?? '').split(',').map((candidate) => candidate.trim().split(/\s+/)[0] ?? '')
  return [element.getAttribute('src') ?? '', ...srcset].filter((url) => url !== '')
}

/**
 * README HTML without images from other sites (D36, setting off): each such image becomes its alt text (or nothing),
 * `<picture>` sources from other sites are dropped. The backend's CSP blocks them too, but only where the backend
 * serves the page (not on the Vite dev server), and a blocked image would still show as a broken image.
 */
export function withoutExternalImages(html: string, origin: string): string {
  const document = new DOMParser().parseFromString(html, 'text/html')
  const external = (url: string): boolean => {
    try {
      return new URL(url, origin).origin !== origin
    } catch {
      return true
    }
  }
  for (const source of document.querySelectorAll('source')) {
    if (urlsOf(source).some(external)) source.remove()
  }
  for (const image of document.querySelectorAll('img')) {
    if (!urlsOf(image).some(external)) continue
    const alt = image.getAttribute('alt') ?? ''
    if (alt) {
      const text = document.createElement('span')
      text.className = 'readme-image-alt'
      text.textContent = alt
      image.replaceWith(text)
    } else {
      image.remove()
    }
  }
  return document.body.innerHTML
}
