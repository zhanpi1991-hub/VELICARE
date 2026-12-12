import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Explore from './Explore'
import type { Campaign } from '../lib/types'

const campaigns: Partial<Campaign>[] = [
  { id: 'unicef-wash', title: 'UNICEF WASH', summary: 'Water', category: 'clean_water', region: 'Global', countries: ['GLOBAL'],
    listing_type: 'informational', source_status: 'official_source_verified', accepts_veilcare_donations: false,
    organization: { id: 'unicef', name: 'UNICEF', verification_status: 'official_source_verified', veilcare_authorized: false } as Campaign['organization'] },
  { id: 'demo-x', title: '[DEMO] Water Points', summary: 'Fictional', category: 'clean_water', region: 'Fictional', countries: ['DEMO'],
    listing_type: 'demonstration', source_status: 'demonstration_only', accepts_veilcare_donations: true, organization: null },
]

describe('Explore', () => {
  afterEach(() => vi.restoreAllMocks())

  it('renders listings with honest status badges', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(campaigns), { status: 200 }))
    render(<MemoryRouter><Explore /></MemoryRouter>)
    expect(await screen.findByText('UNICEF WASH')).toBeInTheDocument()
    expect(screen.getAllByText('Informational listing').length).toBeGreaterThan(0)
    expect(screen.getAllByText('Demonstration only').length).toBeGreaterThan(0)
    expect(screen.getByText('2 listings')).toBeInTheDocument()
  })

  it('shows an error state with retry when the API is down', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('network'))
    render(<MemoryRouter><Explore /></MemoryRouter>)
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot reach the VEILCARE API')
    expect(screen.getByRole('button', { name: /try again/i })).toBeInTheDocument()
  })
})
