import type {
  AddressCheck, AuditEvent, Campaign, CampaignDetail, Challenge, CredentialIssued, DonationIntent,
  DonationIntentCreated, ImpactSummary, Organization, PaymentConfig, PaymentMode, PresentationResult, ReceiptCheck,
} from './types'

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(path, {
      ...init,
      headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
    })
  } catch {
    throw new ApiError(0, 'Cannot reach the VEILCARE API. Is the backend running on port 8000?')
  }
  if (!res.ok) {
    let message = `Request failed (${res.status})`
    try {
      const body = await res.json()
      if (typeof body.detail === 'string') message = body.detail
      else if (Array.isArray(body.detail)) message = body.detail.map((d: { msg: string }) => d.msg).join('; ')
    } catch { /* non-JSON error */ }
    throw new ApiError(res.status, message)
  }
  return res.json() as Promise<T>
}

const post = <T,>(path: string, body: unknown) => request<T>(path, { method: 'POST', body: JSON.stringify(body) })

export const api = {
  campaigns: (params: Record<string, string> = {}) => {
    const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v)).toString()
    return request<Campaign[]>(`/api/campaigns${qs ? `?${qs}` : ''}`)
  },
  campaign: (id: string) => request<CampaignDetail>(`/api/campaigns/${encodeURIComponent(id)}`),
  organizations: () => request<Organization[]>('/api/organizations'),
  paymentConfig: () => request<PaymentConfig>('/api/payments/config'),
  checkAddress: (address: string) => post<AddressCheck>('/api/payments/check-address', { address }),
  createIntent: (campaign_id: string, amount_zat: number, mode: PaymentMode) =>
    post<DonationIntentCreated>('/api/donations/intents', { campaign_id, amount_zat, mode }),
  intent: (id: string) => request<DonationIntent>(`/api/donations/intents/${id}`),
  simulateConfirm: (id: string) => post<DonationIntent>(`/api/donations/intents/${id}/simulate-confirmation`, {}),
  verifyReceipt: (receipt_token: string) => post<ReceiptCheck>('/api/receipts/verify', { receipt_token }),
  impact: () => request<ImpactSummary>('/api/impact/summary'),
  auditEvents: (limit = 50) => request<AuditEvent[]>(`/api/audit/events?limit=${limit}`),
  auditVerify: () => request<{ valid: boolean; events_checked: number; first_broken_id: number | null }>('/api/audit/verify'),
  identitySchema: () => request<{ claims: Record<string, unknown>; never_collected: string[] }>('/api/identity/schema'),
  issueCredential: (holder_jwk: JsonWebKey, claims: Record<string, unknown>) =>
    post<CredentialIssued>('/api/identity/credentials/issue', { holder_jwk, claims }),
  revokeCredential: (jti: string) => post<{ revoked: boolean }>(`/api/identity/credentials/${jti}/revoke`, {}),
  challenge: (purpose = 'program-eligibility') => post<Challenge>('/api/identity/challenges', { purpose }),
  verifyPresentation: (presentation: string, nonce: string) =>
    post<PresentationResult>('/api/identity/presentations/verify', { presentation, nonce }),
}
