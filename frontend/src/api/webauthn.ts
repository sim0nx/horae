// WebAuthn helpers. The backend sends options in the WebAuthn JSON form (py_webauthn `options_to_json`)
// and expects `PublicKeyCredential.toJSON()` back, so the browser's own JSON helpers are enough.

type JsonObject = Record<string, unknown>

interface PublicKeyCredentialStatic {
  parseCreationOptionsFromJSON?: (options: JsonObject) => PublicKeyCredentialCreationOptions
  parseRequestOptionsFromJSON?: (options: JsonObject) => PublicKeyCredentialRequestOptions
}

function credentialStatic(): PublicKeyCredentialStatic | null {
  if (typeof window === 'undefined' || !('PublicKeyCredential' in window)) return null
  return window.PublicKeyCredential as unknown as PublicKeyCredentialStatic
}

export function webauthnSupported(): boolean {
  const pkc = credentialStatic()
  return !!pkc?.parseCreationOptionsFromJSON && !!pkc.parseRequestOptionsFromJSON && !!navigator.credentials
}

function toJson(credential: Credential | null): JsonObject {
  if (!credential) throw new Error('No credential returned')
  const pkc = credential as Credential & { toJSON?: () => JsonObject }
  if (typeof pkc.toJSON !== 'function') throw new Error('This browser cannot serialize security key responses')
  return pkc.toJSON()
}

export async function createCredential(options: JsonObject): Promise<JsonObject> {
  const pkc = credentialStatic()
  if (!pkc?.parseCreationOptionsFromJSON) throw new Error('Security keys are not supported by this browser')
  const publicKey = pkc.parseCreationOptionsFromJSON(options)
  return toJson(await navigator.credentials.create({ publicKey }))
}

export async function getAssertion(options: JsonObject): Promise<JsonObject> {
  const pkc = credentialStatic()
  if (!pkc?.parseRequestOptionsFromJSON) throw new Error('Security keys are not supported by this browser')
  const publicKey = pkc.parseRequestOptionsFromJSON(options)
  return toJson(await navigator.credentials.get({ publicKey }))
}
