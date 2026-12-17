/**
 * Endpoint constants for the Sentinel Auth API.
 *
 * These are the ONLY place where URL paths are written. Keeping them here
 * means the interceptor's "do not refresh" list and the API modules can never
 * drift apart.
 *
 * All paths are relative to the API base URL (see `config.ts`).
 */

/** Browser-callable API roots. */
export const API_ROOTS = {
  auth: '/auth',
  admin: '/admin',
  alerts: '/alerts',
  policies: '/policies',
  devices: '/devices',
  loginAttempts: '/login-attempts',
  manager: '/manager',
} as const

export const ENDPOINTS = {
  auth: {
    login: '/auth/login',
    mfaVerify: '/auth/mfa/verify',
    refresh: '/auth/refresh',
    logout: '/auth/logout',
    logoutAll: '/auth/logout-all',
    me: '/auth/me',
    register: '/auth/register',
    sessions: '/auth/sessions',
    session: (sessionId: string) => `/auth/sessions/${sessionId}`,
  },
  admin: {
    users: '/admin/users',
    userRoles: (userId: string) => `/admin/users/${userId}/roles`,
    userRole: (userId: string, roleId: string) =>
      `/admin/users/${userId}/roles/${roleId}`,
    userLock: (userId: string) => `/admin/users/${userId}/lock`,
    userMfa: (userId: string) => `/admin/users/${userId}/mfa`,
    auditLogs: '/admin/audit-logs',
  },
  alerts: {
    list: '/alerts',
    detail: (alertId: string) => `/alerts/${alertId}`,
    evidence: (alertId: string) => `/alerts/${alertId}/evidence`,
    timeline: (alertId: string) => `/alerts/${alertId}/timeline`,
    acknowledge: (alertId: string) => `/alerts/${alertId}/acknowledge`,
    /**
     * Deprecated in M16: the backend answers 410 Gone. A closure requires a
     * submitted investigation and an independent Manager approval.
     */
    resolve: (alertId: string) => `/alerts/${alertId}/resolve`,
    assign: (alertId: string) => `/alerts/${alertId}/assign`,
    actions: (alertId: string) => `/alerts/${alertId}/actions`,
    // M16 investigation governance
    startInvestigation: (alertId: string) => `/alerts/${alertId}/start-investigation`,
    submitReview: (alertId: string) => `/alerts/${alertId}/submit-review`,
    approve: (alertId: string) => `/alerts/${alertId}/approve`,
    requestReinvestigation: (alertId: string) =>
      `/alerts/${alertId}/request-reinvestigation`,
    investigations: (alertId: string) => `/alerts/${alertId}/investigations`,
    reviews: (alertId: string) => `/alerts/${alertId}/reviews`,
  },
  policies: {
    list: '/policies',
    detail: (policyId: string) => `/policies/${policyId}`,
    submit: (policyId: string) => `/policies/${policyId}/submit`,
    approve: (policyId: string) => `/policies/${policyId}/approve`,
    requestChanges: (policyId: string) => `/policies/${policyId}/request-changes`,
    activate: (policyId: string) => `/policies/${policyId}/activate`,
    revisions: (policyId: string) => `/policies/${policyId}/revisions`,
    reviews: (policyId: string) => `/policies/${policyId}/reviews`,
  },
  devices: {
    list: '/devices',
    check: '/devices/check',
    register: '/devices',
    remove: (deviceId: string) => `/devices/${deviceId}`,
    removeAll: '/devices/all',
    pending: '/devices/pending',
    pendingComplete: (requestId: string) =>
      `/devices/pending/${requestId}/complete`,
    pendingApprove: (requestId: string) =>
      `/devices/pending/${requestId}/approve`,
  },
  loginAttempts: {
    list: '/login-attempts',
  },
  manager: {
    dashboard: '/manager/dashboard',
    trends: '/manager/trends',
    alerts: '/manager/alerts',
    socKpi: '/manager/soc-kpi',
    mlStats: '/manager/ml-stats',
  },
} as const
