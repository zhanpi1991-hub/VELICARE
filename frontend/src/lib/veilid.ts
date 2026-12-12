/**
 * VEIL ID holder wallet (browser side of SD-JWT, RFC 9901).
 *
 * - The holder key pair is generated with WebCrypto (ECDSA P-256) as NON-EXTRACTABLE and stored
 *   in IndexedDB. The private key never leaves this browser and is never serialized.
 * - Presentations select a subset of disclosures and append a Key-Binding JWT (typ "kb+jwt")
 *   signed over { nonce, aud, iat, sd_hash }, where sd_hash = b64url(SHA-256(presented SD-JWT)).
 * No custom cryptography: only WebCrypto primitives in the shape the RFC specifies.
 */

const DB_NAME = 'veilcare-veilid'
const STORE = 'keys'
const KEY_ID = 'holder'
const CRED_KEY = 'veilcare.veilid.credential'

export interface Disclosure {
  encoded: string
  name: string
  value: unknown
}

export interface StoredCredential {
  sd_jwt: string
  jti: string
  issued_at: string
  expires_at: string
}

// ---------- base64url ----------
export function b64urlEncode(bytes: ArrayBuffer | Uint8Array): string {
  const arr = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes)
  let s = ''
  for (const b of arr) s += String.fromCharCode(b)
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

export function b64urlDecodeToString(input: string): string {
  const pad = input.length % 4 === 0 ? '' : '='.repeat(4 - (input.length % 4))
  const bin = atob(input.replace(/-/g, '+').replace(/_/g, '/') + pad)
  const bytes = Uint8Array.from(bin, (c) => c.charCodeAt(0))
  return new TextDecoder().decode(bytes)
}

const utf8 = (s: string) => new TextEncoder().encode(s)

// ---------- SD-JWT parsing ----------
export function parseIssuance(sdJwt: string): { jwt: string; disclosures: Disclosure[]; payload: Record<string, unknown> } {
  const parts = sdJwt.split('~')
  const jwt = parts[0]
  const disclosures: Disclosure[] = parts
    .slice(1)
    .filter(Boolean)
    .map((encoded) => {
      const arr = JSON.parse(b64urlDecodeToString(encoded)) as unknown[]
      if (arr.length !== 3 || typeof arr[1] !== 'string') throw new Error('Unsupported disclosure format')
      return { encoded, name: arr[1], value: arr[2] }
    })
  const payload = JSON.parse(b64urlDecodeToString(jwt.split('.')[1])) as Record<string, unknown>
  return { jwt, disclosures, payload }
}

// ---------- key storage (IndexedDB, non-extractable) ----------
function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1)
    req.onupgradeneeded = () => req.result.createObjectStore(STORE)
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error)
  })
}

async function idb<T>(mode: IDBTransactionMode, fn: (s: IDBObjectStore) => IDBRequest): Promise<T> {
  const db = await openDb()
  return new Promise<T>((resolve, reject) => {
    const tx = db.transaction(STORE, mode)
    const req = fn(tx.objectStore(STORE))
    req.onsuccess = () => resolve(req.result as T)
    req.onerror = () => reject(req.error)
  })
}

export async function getHolderKey(): Promise<CryptoKeyPair | undefined> {
  return idb<CryptoKeyPair | undefined>('readonly', (s) => s.get(KEY_ID))
}

export async function getOrCreateHolderKey(): Promise<CryptoKeyPair> {
  const existing = await getHolderKey()
  if (existing) return existing
  const pair = (await crypto.subtle.generateKey({ name: 'ECDSA', namedCurve: 'P-256' }, false, ['sign', 'verify'])) as CryptoKeyPair
  await idb('readwrite', (s) => s.put(pair, KEY_ID))
  return pair
}

export async function publicJwk(pair: CryptoKeyPair): Promise<JsonWebKey> {
  const jwk = await crypto.subtle.exportKey('jwk', pair.publicKey)
  return { kty: jwk.kty, crv: jwk.crv, x: jwk.x, y: jwk.y }
}

export async function deleteHolderKey(): Promise<void> {
  await idb('readwrite', (s) => s.delete(KEY_ID))
}

// ---------- credential storage ----------
export function loadCredential(): StoredCredential | null {
  const raw = localStorage.getItem(CRED_KEY)
  return raw ? (JSON.parse(raw) as StoredCredential) : null
}
export function saveCredential(c: StoredCredential) {
  localStorage.setItem(CRED_KEY, JSON.stringify(c))
}
export function clearCredential() {
  localStorage.removeItem(CRED_KEY)
}

// ---------- presentation ----------
export async function sha256b64url(text: string): Promise<string> {
  return b64urlEncode(await crypto.subtle.digest('SHA-256', utf8(text)))
}

export async function createPresentation(
  sdJwt: string, discloseNames: string[], nonce: string, aud: string, key: CryptoKey,
): Promise<string> {
  const { jwt, disclosures } = parseIssuance(sdJwt)
  const chosen = disclosures.filter((d) => discloseNames.includes(d.name)).map((d) => d.encoded)
  const presented = [jwt, ...chosen, ''].join('~')
  const header = b64urlEncode(utf8(JSON.stringify({ alg: 'ES256', typ: 'kb+jwt' })))
  const payload = b64urlEncode(
    utf8(JSON.stringify({ nonce, aud, iat: Math.floor(Date.now() / 1000), sd_hash: await sha256b64url(presented) })),
  )
  const signingInput = `${header}.${payload}`
  // WebCrypto ECDSA output is r||s (IEEE P1363), which is exactly the JOSE ES256 format.
  const sig = await crypto.subtle.sign({ name: 'ECDSA', hash: 'SHA-256' }, key, utf8(signingInput))
  return `${presented}${signingInput}.${b64urlEncode(sig)}`
}
