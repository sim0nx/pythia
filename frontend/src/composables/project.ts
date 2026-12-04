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

/** "Name <mail>" credits from the core metadata (`author`, `author_email`, or the maintainer fields). */
export function credits(name: unknown, email: unknown): string | null {
  const parts = [typeof name === 'string' ? name.trim() : '', typeof email === 'string' ? email.trim() : ''].filter(Boolean)
  return parts.length ? parts.join(', ') : null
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
