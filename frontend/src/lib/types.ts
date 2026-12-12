export type ListingType = 'informational' | 'demonstration' | 'partner_authorized'
export type SourceStatus = 'official_source_verified' | 'source_check_pending' | 'demonstration_only'
export type Category = 'medical_aid' | 'education' | 'clean_water' | 'disaster_relief' | 'environment' | 'humanitarian'

export interface Organization {
  id: string
  name: string
  official_url: string
  headquarters: string
  operating_regions: string
  description: string
  verification_status: 'official_source_verified' | 'organization_verified' | 'unverified'
  source_checked_at: string | null
  source_check_note: string | null
  official_donation_url: string | null
  veilcare_authorized: boolean
}

export interface Campaign {
  id: string
  title: string
  summary: string
  category: Category
  region: string
  countries: string[]
  listing_type: ListingType
  source_status: SourceStatus
  source_url: string | null
  source_checked_at: string | null
  source_published_at: string | null
  source_check_note: string | null
  accepts_veilcare_donations: boolean
  organization: Organization | null
}

export interface CampaignUpdate {
  date: string
  kind: string
  title: string
  body: string
  evidence_url: string | null
  is_demo: boolean
}

export interface Progress {
  goal_zat: number | null
  confirmed_testnet_zat: number
  simulated_zat: number
  confirmed_testnet_count: number
  simulated_count: number
}

export interface CampaignDetail extends Campaign {
  updates: CampaignUpdate[]
  progress: Progress | null
}

export type PaymentMode = 'simulated' | 'testnet_manual'

export interface DonationIntent {
  id: string
  campaign_id: string
  amount_zat: number
  network: string
  mode: PaymentMode
  simulated: boolean
  recipient_address: string | null
  payment_uri: string | null
  reference: string
  status: 'awaiting_payment' | 'confirmed' | 'expired'
  created_at: string
  expires_at: string
  confirmed_at: string | null
  txid: string | null
  confirmation_method: string | null
}

export interface DonationIntentCreated extends DonationIntent {
  receipt_token: string
}

export interface PaymentConfig {
  network: string
  simulation_enabled: boolean
  testnet_enabled: boolean
  testnet_blocker: string | null
  confirmation_method: string
}

export interface ReceiptCheck {
  valid: boolean
  campaign_title?: string | null
  amount_zat?: number | null
  status?: string | null
  simulated?: boolean | null
  network?: string | null
  confirmed_at?: string | null
  txid?: string | null
}

export interface AddressCheck {
  valid: boolean
  network: string | null
  kind: string | null
  reason: string | null
}

export interface ImpactSummary {
  organizations: number
  listings_by_type: Record<string, number>
  listings_by_category: Record<string, number>
  sources_verified: number
  sources_pending: number
  veilcare_authorized_partners: number
  donation_intents_by_status: Record<string, number>
  credentials_issued: number
  demo_campaign_progress: (Progress & { campaign_id: string; title: string })[]
  note: string
}

export interface AuditEvent {
  id: number
  at: string
  actor: string
  action: string
  subject_type: string
  subject_id: string
  detail: string
  prev_hash: string
  hash: string
}

export interface CredentialIssued {
  sd_jwt: string
  jti: string
  issued_at: string
  expires_at: string
  credential_type: string
  disclaimer: string
}

export interface Challenge {
  nonce: string
  audience: string
  purpose: string
}

export interface PresentationResult {
  verified: boolean
  disclosed_claims: Record<string, unknown>
  issuer?: string | null
  credential_type?: string | null
  expires_at?: string | null
  error?: string | null
  method: string
}
