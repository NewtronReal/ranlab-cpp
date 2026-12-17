# Phase 14: ranlab-api (FastAPI)

## What was built
- `controller/src/ranlab_controller/api/`:
  - `service.py`: `LabService`, the lab lifecycle (defined → deploying → deployed →
    destroying → defined, or failed), one lock per lab, and `topology()`, which joins
    the definition with what Docker and netd report;
  - `app.py`: the FastAPI routes; `errors.py`: RFC 9457 problem details;
    `models.py`: response models; `main.py`: wiring to real Docker and netd;
    `client.py`: a stdlib HTTP client for the CLI.
- Endpoints: `GET /api/v1/health`, `GET|POST /api/v1/labs`,
  `GET|DELETE /api/v1/labs/{lab}`, `POST /api/v1/labs/{lab}/deploy|destroy`,
  `GET /api/v1/labs/{lab}/topology`.
- `api/openapi.yaml`, generated from code (`make openapi`); a test fails if stale.
- `ranlab serve`; `ranlab up/down --api URL` (or `$RANLAB_API`) go through the API.
- 20 tests: HTTP behaviour with fakes, a concurrency test, the CLI against a real
  uvicorn server on a random port.

## Concepts
- **Layers.** HTTP code only translates (body → `Lab`, exceptions → status codes).
  Decisions live in `LabService`, which has no idea HTTP exists, so it could also sit
  behind a CLI or a gRPC server unchanged.
- **Dependency injection.** The service takes *factories* for Docker and netd. Tests
  pass fakes, production passes the real ones, and creating the app never connects to
  anything (so the OpenAPI export runs on a machine without Docker).
- **Status codes that mean something.** 201 + `Location` for create; 204 for delete;
  404 unknown lab; 409 conflict (exists, still deployed, busy); 413 too big; 415 not
  JSON; 422 invalid lab (with a `problems` list); 502 Docker/netd refused (with netd's
  errno `code`); 503 Docker/netd unreachable. Clients branch on these, not on text.
- **Problem details (RFC 9457).** Every error has the same shape,
  `{"type","title","status","detail"}` with media type `application/problem+json`, including
  FastAPI's own 404s and validation errors, which are re-shaped by exception handlers.
- **async + blocking work.** FastAPI runs on an event loop: one thread serving many
  requests by switching at every `await`. Docker and netd calls block, so they run in a
  thread pool (`run_in_threadpool`); otherwise one deploy would freeze every request.
- **One lock per lab.** Deploy and destroy take a non-blocking lock; a second operation
  on the same lab gets 409 "busy" instead of two reconcilers racing. Other labs
  continue in parallel. The test holds a deploy inside netd with a `threading.Event`
  and checks that a concurrent destroy is refused.
- **OpenAPI from code.** Routes and response models produce the spec, and the file is
  committed so API changes show in diffs. The lab request body is published as
  `#/components/schemas/Lab`, from the same Pydantic model that loads lab files.
- **Normalized storage.** The API stores labs with defaults filled in
  (`driver: linux-bridge`), so clients never need to know the defaults. `ranlab up --api`
  compares normalized forms when the lab already exists.
- **Bind to loopback.** The API has no authentication, and creating containers is
  root-equivalent. `ranlab serve` binds 127.0.0.1 by default and warns otherwise.

## Problems hit
- A test expected the stored definition to equal the input file; the API normalizes it.
  The design is right, so the test changed (and the model documents it).
- Starlette now warns that its TestClient prefers `httpx2`; filtered with a comment.
- With netd in a user namespace (no root here), `curl` deploy reaches the root boundary
  and returns `502` with `EACCES`; the lab is marked `failed` with the reason.

## Debugging
- Interactive docs: run `ranlab serve`, open http://127.0.0.1:8080/docs.
- `curl -s localhost:8080/api/v1/health`: Docker/netd reachability and netd's capabilities.
- Why did deploy fail? `GET /api/v1/labs/<lab>` shows `status: failed` and `error`.
- What is really running? `GET /api/v1/labs/<lab>/topology`; `warnings` says what
  couldn't be observed (e.g. netd down) instead of failing the whole request.
- `409 busy`: another deploy/destroy of that lab is running; wait and retry.
- CI fails with "openapi.yaml is out of date": run `make openapi` and commit.
