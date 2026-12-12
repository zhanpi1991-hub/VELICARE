import { b64urlDecodeToString, b64urlEncode, createPresentation, parseIssuance, sha256b64url } from './veilid'
import { formatZec, parseZecToZat } from './format'

const enc = (o: unknown) => b64urlEncode(new TextEncoder().encode(JSON.stringify(o)))

describe('format', () => {
  it('parses ZEC amounts to zatoshis exactly', () => {
    expect(parseZecToZat('0.1')).toBe(10_000_000)
    expect(parseZecToZat('1.00000001')).toBe(100_000_001)
    expect(parseZecToZat('0')).toBeNull()
    expect(parseZecToZat('1.123456789')).toBeNull()
    expect(parseZecToZat('abc')).toBeNull()
    expect(formatZec(25_000_000)).toBe('0.25')
  })
})

describe('VEIL ID holder', () => {
  const disclosures = [enc(['salt1', 'age_over_18', true]), enc(['salt2', 'region', 'Fictional'])]
  const jwt = `${enc({ alg: 'ES256' })}.${enc({ iss: 'x', _sd: [] })}.sig`
  const issuance = [jwt, ...disclosures, ''].join('~')

  it('round-trips base64url', () => {
    expect(b64urlDecodeToString(b64urlEncode(new TextEncoder().encode('héllo~')))).toBe('héllo~')
  })

  it('parses disclosures', () => {
    const p = parseIssuance(issuance)
    expect(p.disclosures.map((d) => d.name)).toEqual(['age_over_18', 'region'])
    expect(p.payload.iss).toBe('x')
  })

  it('creates a key-bound presentation with only chosen disclosures and a valid signature', async () => {
    const pair = (await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, true, ['sign', 'verify'])) as CryptoKeyPair
    const pres = await createPresentation(issuance, ['age_over_18'], 'nonce-123', 'aud-1', pair.privateKey)
    const parts = pres.split('~')
    expect(parts).toHaveLength(3)
    expect(parts[1]).toBe(disclosures[0])
    const [h, pl, sig] = parts[2].split('.')
    const header = JSON.parse(b64urlDecodeToString(h))
    const payload = JSON.parse(b64urlDecodeToString(pl))
    expect(header).toEqual({ alg: 'ES256', typ: 'kb+jwt' })
    expect(payload.nonce).toBe('nonce-123')
    expect(payload.sd_hash).toBe(await sha256b64url(`${jwt}~${disclosures[0]}~`))
    const sigBytes = Uint8Array.from(atob(sig.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (sig.length % 4)) % 4)), (c) => c.charCodeAt(0))
    const ok = await crypto.subtle.verify({ name: 'ECDSA', hash: 'SHA-256' }, pair.publicKey, sigBytes, new TextEncoder().encode(`${h}.${pl}`))
    expect(ok).toBe(true)
  })
})
