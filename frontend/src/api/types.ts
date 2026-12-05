// Names for the API types, generated from the backend's OpenAPI document (`npm run api:generate`, D42).

import type { components } from './schema'

type Schemas = components['schemas']

export type GlobalPermission = Schemas['GlobalPermission']
export type Restriction = Schemas['Restriction']
export type AuthMethod = Schemas['AuthMethod']
export type MfaMethod = Schemas['MfaMethod']

export const GLOBAL_PERMISSIONS: GlobalPermission[] = [
  'admin',
  'project.create',
  'project.claim',
  'project.manage_any',
  'cache.manage',
  'policy.manage',
  'user.manage',
  'audit.read',
]

// identity
export type Me = Schemas['Me']
export type LoginResult = Schemas['LoginResult']
export type Providers = Schemas['Providers']
export type SessionInfo = Schemas['SessionOut']
export type TotpStart = Schemas['TotpStart']
export type TotpConfirmed = Schemas['TotpConfirmed']
export type RecoveryCodes = Schemas['RecoveryCodes']
export type WebAuthnKey = Schemas['WebAuthnOut']
export type OidcIdentity = Schemas['IdentityOut']
export type ApiKey = Schemas['KeyOut']
export type ApiKeyCreated = Schemas['KeyCreated']
export type KeyPolicy = Schemas['KeyPolicy']
export type User = Schemas['UserOut']
export type UserList = Schemas['UserList']
export type UserStatus = Schemas['UserStatus']
export type Role = Schemas['RoleOut']
export type ServiceAccount = Schemas['ServiceAccountOut']
export type Group = Schemas['GroupOut']
export type GroupMember = Schemas['GroupMemberOut']
export type SecuritySettings = Schemas['SecuritySettingsOut']
export type RoleMapping = Schemas['MappingOut']
export type AuditPage = Schemas['AuditPage']
export type AuditEvent = Schemas['AuditEventOut']

/** Projects an API key may upload to: null = every project its owner may upload to. */
export type ProjectScope = string[] | null

// index
export type Instance = Schemas['Instance']
export type UiOptions = Schemas['UiOptions']
export type ProjectStatus = Schemas['ProjectStatus']
export type ProjectRole = Schemas['ProjectRole']
export type ProjectAction = Schemas['ProjectAction']
export type Project = Schemas['ProjectOut']
export type ProjectSummary = Schemas['ProjectSummary']
export type MyProject = Schemas['MyProject']
export type Release = Schemas['ReleaseOut']
export type ReleaseSummary = Schemas['ReleaseSummary']
export type DistFile = Schemas['FileOut']
export type ProjectMember = Schemas['ProjectMemberOut']
export type MemberCandidate = Schemas['MemberCandidateOut']
export type SearchResults = Schemas['SearchResults']
export type SearchHit = Schemas['SearchHit']
export type SearchOrder = Schemas['Order']

// operations
export type RetentionRules = Schemas['RetentionRules']
export type RetentionMode = Schemas['RetentionMode']
export type ProjectRetention = Schemas['ProjectRetentionOut']
export type RetentionCandidate = Schemas['RetentionCandidate']
export type RetentionResult = Schemas['RetentionResult']
export type EvictionRules = Schemas['EvictionRules']
export type EvictionResult = Schemas['EvictionResult']
export type CacheOverview = Schemas['CacheOverview']
export type CacheProject = Schemas['CacheProject']
export type CacheProjectReport = Schemas['ProjectReport']
export type CachedVersion = Schemas['CachedVersion']
export type PurgeResult = Schemas['PurgeResult']
export type UpstreamSettings = Schemas['UpstreamOut']
export type UpstreamSettingsIn = Schemas['UpstreamIn']
export type UpstreamPolicy = Schemas['UpstreamPolicy']
export type StatsOverview = Schemas['Overview']
export type ProjectStats = Schemas['ProjectStats']
export type UpstreamProject = Schemas['UpstreamProjectOut']
export type DependencyReport = Schemas['DependencyReport']
export type DependencyNode = Schemas['DependencyNode']
