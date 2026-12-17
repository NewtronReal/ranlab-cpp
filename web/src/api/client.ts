// The typed API client. `paths` and `components` are generated from
// api/openapi.yaml (npm run gen:api), so a renamed field or route is a type
// error here, not a surprise in the browser.
import createClient from "openapi-fetch";

import type { components, paths } from "./schema";

export type Schemas = components["schemas"];
export type LabSummary = Schemas["LabSummary"];
export type Problem = Schemas["Problem"];
export type ApiEvent = Schemas["EventModel"];

// Every API error is RFC 9457 problem+json; this keeps its fields.
export class ApiError extends Error {
  readonly status: number;
  readonly problem: Partial<Problem>;

  constructor(status: number, problem: Partial<Problem>) {
    super(problem.detail ?? problem.title ?? `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.problem = problem;
  }
}

// In the browser the API is on the same origin (Vite proxies /api in
// development); tests and scripts pass an absolute base URL.
export function makeClient(baseUrl = "", fetchImpl?: typeof fetch) {
  return createClient<paths>({ baseUrl, ...(fetchImpl ? { fetch: fetchImpl } : {}) });
}

export type Client = ReturnType<typeof makeClient>;

// openapi-fetch returns { data, error, response }: turn that into "data or throw".
export async function unwrap<T>(
  call: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await call;
  if (error !== undefined || data === undefined) {
    throw new ApiError(response.status, (error ?? {}) as Partial<Problem>);
  }
  return data;
}
