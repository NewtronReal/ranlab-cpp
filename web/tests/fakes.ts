// Test doubles: a WebSocket the test drives by hand, and a fetch that answers
// from a table of routes.

export class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  static reset() {
    FakeWebSocket.instances = [];
  }
  static last(): FakeWebSocket {
    const ws = FakeWebSocket.instances.at(-1);
    if (!ws) throw new Error("no WebSocket was opened");
    return ws;
  }

  readonly url: string;
  onmessage: ((m: MessageEvent) => void) | null = null;
  onclose: ((e: CloseEvent) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }
  close() {
    this.closed = true;
  }
  // -- what the server does --
  send(msg: unknown) {
    this.onmessage?.({ data: JSON.stringify(msg) } as MessageEvent);
  }
  drop(code = 1006) {
    this.closed = true;
    this.onclose?.({ code } as CloseEvent);
  }
  query(): URLSearchParams {
    return new URL(this.url).searchParams;
  }
}

export const asWebSocket = FakeWebSocket as unknown as typeof WebSocket;

type Reply = { status?: number; body: unknown };
// A route function also gets the request's body text (for POSTs).
type Answer = Reply | ((url: URL, body: string) => Reply);

// Routes are "METHOD /path"; the first match wins. Records every request.
export function fakeFetch(routes: Record<string, Answer>) {
  const calls: string[] = [];
  const impl = async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = input instanceof Request ? input : new Request(String(input), init);
    const url = new URL(req.url);
    const key = `${req.method} ${url.pathname}`;
    calls.push(`${key}${url.search}`);
    const route = routes[key];
    if (!route) return new Response("not found", { status: 404 });
    const { status = 200, body } = typeof route === "function" ? route(url, await req.text()) : route;
    const type = status >= 400 ? "application/problem+json" : "application/json";
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": type } });
  };
  return { fetch: impl as typeof fetch, calls };
}
