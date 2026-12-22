/**
 * The single source of truth for route authorization.
 *
 * Before this module the app carried THREE parallel copies of the same
 * information:
 *
 *   - `routes.tsx`      — a `<RequireRole roles={[...]}/>` per branch
 *   - `access.ts`       — a prefix → role allow-list
 *   - `navigation.ts`   — a role allow-list per menu item
 *
 * Any of them could drift from the others, and the drift was visible to
 * the user: the route table let ANY authenticated user open `/alerts`
 * while the sidebar and the access check hid it from everyone but the
 * analyst and the manager. This module replaces all three with ONE
 * table — `SECTIONS` — and every consumer derives its behaviour from it:
 *
 *   - `RequireRole`           → `sectionRoles(id)`
 *   - `HomeRedirect`          → `landingPathFor(roles)`
 *   - `resolvePostLoginPath`  → `canAccessPath(path, roles)`
 *   - the sidebar / navigation → `navigationFor(roles)`
 *
 * The role assignments mirror the BACKEND contracts one-to-one. The
 * frontend never widens them: a section may only be entered by a user
 * whose roles (from `GET /auth/me`) intersect the section's roles.
 *
 *   /alerts    → SOC_ANALYST | SECURITY_MANAGER   (app/alerts.py)
 *   /policies  → SECURITY_ADMIN | SECURITY_MANAGER | SOC_ANALYST
 *                 (app/detection.py — D09: the SOC may READ the policies;
 *                  the WRITE half of the screen is gated separately)
 *   /admin/users      → SECURITY_ADMIN            (app/iam.py)
 *   /admin/audit-logs → SECURITY_ADMIN | SECURITY_MANAGER
 *                 (app/iam.py — D09: the Manager may READ the audit trail,
 *                  but NOT the user-management screen)
 *   /manager/* → SECURITY_MANAGER                 (app/manager.py)
 *   /sessions, /devices, /profile → every authenticated user
 *
 * M14 (Step F) splits the admin area in two.  Before, `/admin/*` was ONE
 * section guarded by `SECURITY_ADMIN`, so giving the Manager the audit-log
 * screen would have handed the Manager the whole user directory as well.
 * The audit trail is its own section now: it has its own prefix, its own
 * guard and its own navigation entry, and the user-management section keeps
 * its `SECURITY_ADMIN`-only requirement.
 */

import { PATHS, PATH_PATTERNS } from '@/app/router/paths'
import { UserRole } from '@/types/api'

/** One entry of the sidebar / mobile navigation. */
export interface NavigationEntry {
  label: string
  path: string
}

/**
 * One route of a section.
 *
 * `page` is the key the route table hands to the page factory. The
 * concrete React components for the self-service screens are bound in
 * `routes.tsx`; everything else is still a placeholder.
 */
export interface SectionRoute {
  path: string
  page: string
}

/**
 * A group of routes that share the same access requirement.
 *
 * A section is the unit of authorization: the requirement is declared
 * ONCE here and is consumed by the route guard, the access check and the
 * navigation builder.
 */
export interface SectionPolicy {
  /** Stable identifier used by the route table and the tests. */
  id: string
  /**
   * The path prefixes this section owns. A path belongs to the section
   * whose prefix matches it exactly or as a path segment (`/alerts`
   * matches `/alerts` and `/alerts/abc`, but not `/alertsomething`).
   */
  prefixes: string[]
  /** The concrete routes of the section. */
  routes: SectionRoute[]
  /**
   * How the section is gated.
   *
   *   - `roles`      — a user needs at least one of `roles`.
   *   - `any-session`— every authenticated user may enter; `roles` then
   *                    only decides whether the entries appear in the
   *                    navigation.
   */
  access: 'roles' | 'any-session'
  /** The roles that grant entry (or that see the navigation entries). */
  roles: UserRole[]
  /** The navigation entries the section contributes. */
  nav: NavigationEntry[]
  /** The landing path of the section. */
  landing: string
  /**
   * Landing priority. The highest-priority section the user may enter
   * provides the landing path. Higher wins.
   */
  landingPriority: number
}

/** Every role the backend can assign. */
export const ALL_ROLES: UserRole[] = [
  UserRole.USER,
  UserRole.SOC_ANALYST,
  UserRole.SECURITY_ADMIN,
  UserRole.SECURITY_MANAGER,
]

/**
 * The role table.
 *
 * ORDER MATTERS for two things:
 *   - the navigation entries are rendered in this order;
 *   - `landingPriority` decides which section a user lands on.
 */
export const SECTIONS: SectionPolicy[] = [
  {
    id: 'alerts',
    prefixes: ['/alerts'],
    routes: [
      { path: PATHS.alerts, page: 'alerts' },
      { path: PATH_PATTERNS.alertDetail, page: 'alert-detail' },
    ],
    access: 'roles',
    roles: [UserRole.SOC_ANALYST, UserRole.SECURITY_MANAGER],
    nav: [{ label: 'Cảnh báo', path: PATHS.alerts }],
    landing: PATHS.alerts,
    landingPriority: 20,
  },
  {
    id: 'login-history',
    prefixes: [PATHS.loginHistory],
    routes: [{ path: PATHS.loginHistory, page: 'login-history' }],
    access: 'roles',
    roles: [UserRole.SOC_ANALYST, UserRole.SECURITY_MANAGER],
    nav: [{ label: 'Lịch sử đăng nhập', path: PATHS.loginHistory }],
    landing: PATHS.loginHistory,
    landingPriority: 18,
  },
  {
    id: 'policies',
    prefixes: ['/policies'],
    routes: [
      { path: PATHS.policies, page: 'policies' },
      { path: PATH_PATTERNS.policyDetail, page: 'policy-detail' },
      { path: PATH_PATTERNS.policyRevisions, page: 'policy-revisions' },
      { path: PATH_PATTERNS.policyReviews, page: 'policy-reviews' },
    ],
    access: 'roles',
    roles: [
      UserRole.SECURITY_ADMIN,
      UserRole.SECURITY_MANAGER,
      UserRole.SOC_ANALYST,
    ],
    nav: [{ label: 'Chính sách', path: PATHS.policies }],
    landing: PATHS.policies,
    /*
     * The policy section is below the alert queue on purpose.
     *
     * The `SOC_ANALYST` may READ the policies (D09), so the section became
     * reachable for the analyst too — and the landing path is decided by
     * the highest priority among the REACHABLE sections.  With the policy
     * section above the alert queue, the analyst would land on the policy
     * list instead of the alert queue they actually work in.
     *
     * The ordering still keeps the admin on the user directory (30) and
     * the manager on the dashboard (40).
     */
    landingPriority: 19,
  },
  {
    id: 'admin-users',
    prefixes: [PATHS.adminUsers],
    routes: [{ path: PATHS.adminUsers, page: 'admin-users' }],
    access: 'roles',
    roles: [UserRole.SECURITY_ADMIN],
    nav: [{ label: 'Người dùng', path: PATHS.adminUsers }],
    landing: PATHS.adminUsers,
    landingPriority: 30,
  },
  {
    /*
     * The audit trail is its OWN section (M14, D09).
     *
     * It used to live inside the `/admin` section together with the user
     * directory, which meant the whole section was gated by
     * `SECURITY_ADMIN`.  The Manager needs to READ the audit trail, and
     * granting the section to the Manager would have granted the Manager
     * the user-management screen too — a full IAM surface.
     *
     * Splitting it keeps the two authorizations apart: the Manager may
     * read the trail, and only the Admin may manage users.
     */
    id: 'audit-logs',
    prefixes: [PATHS.auditLogs],
    routes: [{ path: PATHS.auditLogs, page: 'audit-logs' }],
    access: 'roles',
    roles: [UserRole.SECURITY_ADMIN, UserRole.SECURITY_MANAGER],
    nav: [{ label: 'Nhật ký kiểm toán', path: PATHS.auditLogs }],
    landing: PATHS.auditLogs,
    landingPriority: 28,
  },
  {
    id: 'self-service',
    prefixes: [PATHS.sessions, PATHS.devices, PATHS.profile],
    routes: [
      { path: PATHS.sessions, page: 'sessions' },
      { path: PATHS.devices, page: 'devices' },
      { path: PATHS.profile, page: 'profile' },
    ],
    access: 'any-session',
    roles: [...ALL_ROLES],
    nav: [
      { label: 'Phiên đăng nhập', path: PATHS.sessions },
      { label: 'Thiết bị tin cậy', path: PATHS.devices },
      { label: 'Hồ sơ', path: PATHS.profile },
    ],
    landing: PATHS.sessions,
    landingPriority: 10,
  },
  {
    id: 'manager',
    prefixes: ['/manager'],
    routes: [
      { path: PATHS.managerDashboard, page: 'manager-dashboard' },
      { path: PATHS.managerTrends, page: 'manager-trends' },
      { path: PATHS.managerAlerts, page: 'manager-alerts' },
      { path: PATHS.managerSocKpi, page: 'manager-soc-kpi' },
      { path: PATHS.managerMlStats, page: 'manager-ml-stats' },
    ],
    access: 'roles',
    roles: [UserRole.SECURITY_MANAGER],
    nav: [
      { label: 'Tổng quan', path: PATHS.managerDashboard },
      { label: 'Xu hướng', path: PATHS.managerTrends },
      { label: 'Phân tích cảnh báo', path: PATHS.managerAlerts },
      { label: 'KPI SOC', path: PATHS.managerSocKpi },
      { label: 'Thống kê ML', path: PATHS.managerMlStats },
    ],
    landing: PATHS.managerDashboard,
    landingPriority: 40,
  },
]

/**
 * The public routes. They are reachable without a session, so they are
 * never part of a section and never a remembered destination: sending a
 * signed-in user back to `/login` would bounce them straight out again.
 */
export const PUBLIC_PATHS: string[] = [
  PATHS.login,
  PATHS.mfa,
  PATHS.trustedDeviceLogin,
  PATHS.forbidden,
]

/** The section with the given id. Throws when the id is unknown. */
export function section(id: string): SectionPolicy {
  const found = SECTIONS.find((candidate) => candidate.id === id)
  if (!found) {
    throw new Error(`unknown route section: ${id}`)
  }
  return found
}

/** The roles allowed to enter the section with the given id. */
export function sectionRoles(id: string): UserRole[] {
  return section(id).roles
}

// =============================================================================
// Mutation capabilities (M14, Step F)
// =============================================================================
//
// A ROUTE may be readable by more roles than the MUTATIONS behind it.
//
// Decision D01 restricts the `SECURITY_MANAGER` to operational READ access:
// the Manager may open the alert screens and read the evidence and the
// timeline, but the acknowledge / assign / resolve / note / protective-action
// controls are not theirs.  The backend already answers 403 for those
// endpoints (`app/alerts.py`); these helpers let the UI hide the controls
// instead of offering a button that can only fail.
//
// The rules below mirror the backend one-to-one:
//
//   app/alerts.py    → acknowledge, assign, resolve, actions, timeline POST
//                       ⇒ SOC_ANALYST only
//   app/detection.py → POST /policies, PUT /policies/{id}, POST …/activate
//                       ⇒ SECURITY_ADMIN only
//
// They are ROLE lists, not route lookups: the frontend must not duplicate
// the permission logic in unrelated components, and one table is the only
// place a second copy could appear.

/** The roles that may perform the operational alert mutations. */
export const ALERT_MUTATION_ROLES: UserRole[] = [UserRole.SOC_ANALYST]

/**
 * The roles that may create, edit, submit or activate a detection policy.
 *
 * M15 keeps the activation with the Admin who submits the revision: the
 * Manager approves, the Admin puts it into service.
 */
export const POLICY_MUTATION_ROLES: UserRole[] = [UserRole.SECURITY_ADMIN]

/**
 * The roles that may review a submitted policy revision (M15).
 *
 * The Manager approves or requests changes.  The backend refuses a
 * self-review (403) even when the caller holds both roles, so the UI
 * additionally compares the caller's UUID with the author and submitter.
 */
export const POLICY_REVIEW_ROLES: UserRole[] = [UserRole.SECURITY_MANAGER]

/** The roles that may activate an approved revision (M15). */
export const POLICY_ACTIVATION_ROLES: UserRole[] = [UserRole.SECURITY_ADMIN]

/**
 * May a user holding these roles perform the operational alert mutations?
 *
 * `false` for the `SECURITY_MANAGER`: the Manager reads the alert screens
 * read-only (D01, D04).
 */
export function canMutateAlerts(roles: UserRole[]): boolean {
  return ALERT_MUTATION_ROLES.some((role) => roles.includes(role))
}

/**
 * May a user holding these roles write a detection policy?
 *
 * `false` for the `SOC_ANALYST` (D09: the SOC READS the policies) and for
 * the `SECURITY_MANAGER` (D01: the Manager does not own the policy
 * lifecycle).
 */
export function canWritePolicies(roles: UserRole[]): boolean {
  return POLICY_MUTATION_ROLES.some((role) => roles.includes(role))
}

/**
 * May a user holding these roles review a submitted policy?
 *
 * Mirrors `POST /policies/{id}/approve` and `…/request-changes`
 * (`SECURITY_MANAGER` only).
 */
export function canReviewPolicies(roles: UserRole[]): boolean {
  return POLICY_REVIEW_ROLES.some((role) => roles.includes(role))
}

/**
 * May a user holding these roles activate an approved revision?
 *
 * Mirrors `POST /policies/{id}/activate` (`SECURITY_ADMIN` only).
 */
export function canActivatePolicies(roles: UserRole[]): boolean {
  return POLICY_ACTIVATION_ROLES.some((role) => roles.includes(role))
}

// =============================================================================
// Separation of Duties — role-assignment validation (M14, decision D03)
// =============================================================================
//
// The backend refuses a conflicting grant with a 409 and refuses a
// self-grant with a 403.  The UI has to say the same thing BEFORE the
// request is sent: an administrator who is told "tài khoản này đã có vai
// trò SOC_ANALYST" understands the rule immediately, whereas one who only
// sees a 409 has already sent a request the server will refuse.
//
// The rule lives here, next to the other role tables, so there is exactly
// ONE copy of it in the frontend.

/** The mutually exclusive privileged roles. */
export const PRIVILEGED_ROLES: UserRole[] = [
  UserRole.SECURITY_ADMIN,
  UserRole.SOC_ANALYST,
  UserRole.SECURITY_MANAGER,
]

/** The base role every account carries. */
export const BASE_ROLE: UserRole = UserRole.USER

/**
 * The privileged role the account ALREADY holds, if any.
 *
 * `undefined` when the account holds none — the grant is legal.
 */
export function existingPrivilegedRole(roles: UserRole[]): UserRole | undefined {
  return roles.find((role) => PRIVILEGED_ROLES.includes(role))
}

/**
 * The reason a role grant must not be sent, or `null` when it is legal.
 *
 * Two reasons, both mirroring the backend:
 *   - the account already holds a privileged role → the backend answers
 *     409 (Separation of Duties, D03);
 *   - the grant is to the administrator's OWN account → the backend answers
 *     403 (an administrator may not approve themselves).
 */
export function roleGrantConflict(options: {
  /** The roles the TARGET account currently holds. */
  targetRoles: UserRole[]
  /** The role the administrator wants to grant. */
  requestedRole: UserRole
  /** Is the target the administrator's own account? */
  isSelf: boolean
}): string | null {
  const { targetRoles, requestedRole, isSelf } = options

  if (isSelf && PRIVILEGED_ROLES.includes(requestedRole)) {
    return 'Bạn không thể tự cấp vai trò đặc quyền cho chính mình — quyền này phải do quản trị viên khác cấp.'
  }

  const held = existingPrivilegedRole(targetRoles)
  if (held && held === requestedRole) {
    return `Tài khoản này đã có vai trò ${held}. Cấp lại sẽ không có tác dụng.`
  }
  if (held) {
    return `Tài khoản này đã có vai trò đặc quyền ${held}. Theo nguyên tắc phân tách trách nhiệm, một tài khoản chỉ được giữ một vai trò đặc quyền — hãy thu hồi ${held} trước khi cấp ${requestedRole}.`
  }

  return null
}

/** Strip the query string and the fragment from a path. */
function pathnameOf(path: string): string {
  return path.split('?')[0].split('#')[0]
}

/**
 * The section that owns a path, or `null` when the path belongs to no
 * section (the public tree, or an unknown URL).
 *
 * The longest matching prefix wins, so `/manager/alerts` belongs to the
 * manager section even though `/alerts` is also a prefix somewhere.
 */
export function sectionForPath(
  path: string | null | undefined,
): SectionPolicy | null {
  if (!path) return null
  const pathname = pathnameOf(path)

  let best: SectionPolicy | null = null
  let bestLength = -1

  for (const candidate of SECTIONS) {
    for (const prefix of candidate.prefixes) {
      const matches =
        pathname === prefix || pathname.startsWith(`${prefix}/`)
      if (matches && prefix.length > bestLength) {
        best = candidate
        bestLength = prefix.length
      }
    }
  }

  return best
}

/**
 * May a user holding these roles be sent to this path?
 *
 * A path that belongs to no section is open to every authenticated user.
 * The check is a pure function of the section table, so it can never
 * disagree with the route guard.
 */
export function canAccessPath(
  path: string | null | undefined,
  roles: UserRole[],
): boolean {
  if (!path) return false

  const owner = sectionForPath(path)
  if (!owner) return true

  if (owner.access === 'any-session') return true

  return owner.roles.some((role) => roles.includes(role))
}

/** Convert a React Router pattern into a regular expression source. */
function patternToRegExpSource(pattern: string): string {
  return pattern
    .split('/')
    .map((segment) =>
      segment.startsWith(':')
        ? '[^/]+'
        : segment.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'),
    )
    .join('/')
}

/**
 * Is the path one of the app's own routes?
 *
 * Used to reject a remembered destination that points at a URL the app
 * does not have: the user would land on the 404 page instead of a screen
 * they can use.
 */
export function isKnownPath(path: string | null | undefined): boolean {
  if (!path) return false
  const pathname = pathnameOf(path)

  if (pathname === PATHS.home) return true
  if (PUBLIC_PATHS.includes(pathname)) return true

  for (const candidate of SECTIONS) {
    for (const route of candidate.routes) {
      const regexp = new RegExp(`^${patternToRegExpSource(route.path)}$`)
      if (regexp.test(pathname)) return true
    }
  }

  return false
}

/**
 * The landing path for a set of roles.
 *
 * The highest-priority section the user may enter wins. When the user
 * holds no known role the home route is returned: it is the only route
 * that needs no role at all.
 */
export function landingPathFor(roles: UserRole[]): string {
  let best: SectionPolicy | null = null

  for (const candidate of SECTIONS) {
    const reachable =
      candidate.access === 'any-session'
        ? roles.length > 0
        : candidate.roles.some((role) => roles.includes(role))
    if (!reachable) continue
    if (!best || candidate.landingPriority > best.landingPriority) {
      best = candidate
    }
  }

  return best ? best.landing : PATHS.home
}

/**
 * The navigation entries a user may see.
 *
 * The entries come from the sections the user's roles allow, so a link is
 * never shown for a screen the user would get a 403 for.
 */
export function navigationFor(roles: UserRole[]): NavigationEntry[] {
  if (roles.length === 0) return []

  const items: NavigationEntry[] = []
  for (const candidate of SECTIONS) {
    if (candidate.access === 'roles') {
      if (!candidate.roles.some((role) => roles.includes(role))) continue
    }
    items.push(...candidate.nav)
  }
  return items
}

/**
 * Where to send the user after a successful login.
 *
 * The remembered destination wins only when it is a real route AND the
 * signed-in roles allow it. Otherwise the role-aware landing page does.
 * The result is always reachable, so the login flow can never end on the
 * forbidden screen or in a redirect loop.
 */
export function resolvePostLoginPath(
  remembered: string | null | undefined,
  roles: UserRole[],
): string {
  const landing = landingPathFor(roles)

  if (!remembered) return landing

  const pathname = pathnameOf(remembered)

  // The public tree is never restored: `/login` would bounce the
  // signed-in user straight back out.
  if (PUBLIC_PATHS.includes(pathname)) return landing

  if (!isKnownPath(remembered)) return landing
  if (!canAccessPath(remembered, roles)) return landing

  return remembered
}
