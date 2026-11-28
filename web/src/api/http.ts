export class ApiError extends Error {
  constructor(public readonly status: number, message: string, public readonly code?: string) {
    super(message)
    this.name = 'ApiError'
  }
}

export class NetworkError extends Error {
  constructor(message: string, options?: ErrorOptions) {
    super(message, options)
    this.name = 'NetworkError'
  }
}

export async function request(path: string, init?: RequestInit): Promise<Response> {
  const signal = AbortSignal.timeout(10_000)
  let response: Response
  try {
    response = await fetch(path, { ...init, signal })
  } catch (cause) {
    throw new NetworkError(signal.aborted ? 'Request timed out.' : 'Could not reach the server.', { cause })
  }
  if (!response.ok) {
    const body: unknown = await response.json().catch(() => null)
    const detail = body && typeof body === 'object' && 'detail' in body ? body.detail : undefined
    if (detail && typeof detail === 'object'
      && 'code' in detail && typeof detail.code === 'string'
      && 'message' in detail && typeof detail.message === 'string') {
      throw new ApiError(response.status, detail.message, detail.code)
    }
    throw new ApiError(response.status, typeof detail === 'string' && detail ? detail : `HTTP ${response.status}`)
  }
  return response
}

export async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  try {
    return await response.json()
  } catch (cause) {
    if (cause instanceof TypeError || (cause instanceof DOMException && ['AbortError', 'TimeoutError'].includes(cause.name))) {
      throw new NetworkError('Response interrupted or timed out.', { cause })
    }
    throw cause
  }
}
