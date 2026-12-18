import '@testing-library/jest-dom/vitest'

// Node >= 18 exposes its own Request/Response (undici) in the jsdom
// environment, while AbortSignal comes from jsdom.  React Router builds a
// Request with jsdom's AbortSignal and undici rejects it ("Expected signal to
// be an instance of AbortSignal").  The app itself never uses Request, so the
// test environment wraps it to drop the incompatible signal.
if (typeof globalThis.Request === 'function') {
  const RealRequest = globalThis.Request
  class TestRequest extends RealRequest {
    constructor(input: RequestInfo | URL, init?: RequestInit) {
      super(input, init ? { ...init, signal: undefined } : init)
    }
  }
  globalThis.Request = TestRequest as typeof Request
}

// jsdom does not implement matchMedia; TanStack Query and some UI code
// expect it to exist.
if (!window.matchMedia) {
  window.matchMedia = ((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof window.matchMedia
}
