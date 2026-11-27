# ADR-0003: Single-image simulated services, runtime fault injection, Colima

- **Status:** Accepted
- **Date:** 2026-11-27
- **Phase:** 2

## Problem

The agents need **real telemetry from real failures** to investigate, not
hardcoded incidents. We must run a small distributed microservice environment
on an **8 GB M1 laptop**, be able to create specific failures on demand, and
capture ground-truth root causes for benchmarking — all with a tiny footprint.

## Decisions

### 1. One image, many roles (config-driven services)
All simulated services (`api-gateway`, `order-service`, `payment-service`) run
the **same image**; environment variables set each container's name, port,
business endpoint, and downstream dependencies.

- *Alternatives:* a separate codebase/image per service. Rejected: duplicated
  code and build time for services that are behaviourally identical; more to
  maintain for zero benefit at this scale.
- *Trade-off:* services can't yet diverge in business logic. Acceptable — the
  investigation signal (logs/metrics/traces/cascades) is what matters, and the
  config seam lets a service specialise later if a scenario needs it.

### 2. Runtime fault injection via a control endpoint
Faults (`latency`, `error`, `cpu`, `memory`, `crash`) are injected at runtime
through `POST /_control/fault` and applied at the start of each business
request.

- *Alternatives:* restart a container with fault env vars per scenario.
  Rejected: slower, coarser, and can't model "fault starts mid-traffic."
- *Trade-off:* faults live in the app process (not the kernel/infra). For
  app-level incidents this is realistic; true infra faults (OOM-kill, node
  pressure) are approximated and can be deepened later.

### 3. Labeled scenarios as the benchmark answer key
Each `scenarios/*.yaml` encodes the injected fault(s), the **known root cause**,
and expected symptoms. This is the ground truth the four architectures will be
scored against (see `docs/EVALUATION.md`). The `order-error-spike` scenario
deliberately keeps the deepest service (payment) healthy as a **distractor**.

### 4. Colima instead of Docker Desktop
Container runtime is **Colima** (capped at 2 CPU / 3 GB / 20 GB), not Docker
Desktop.

- *Alternatives:* Docker Desktop. Rejected on an 8 GB machine: its VM idles at
  ~2 GB and it's a heavy GUI app.
- *Trade-off:* no GUI; CLI only. Fine for this project. Same `docker` /
  `docker compose` commands.

## Failure behavior

Faults are always cleared by the driver (even on error) so no injected fault
leaks between runs. Containers are memory-capped (256 MB) and `restart:
unless-stopped`, so a `crash` fault is followed by an automatic restart —
itself a realistic, observable event.

## How we measure effectiveness

- End-to-end verified: healthy checkout = 5/5 × 200; latency scenario = 10/10 ×
  502 at ~3.4 s (cascade through the timeout); error scenario = 10/10 × 502 with
  payment untouched.
- Footprint measured: ~40–50 MB per container (~140 MB total), well within the
  8 GB budget.
- Telemetry is machine-readable (JSON logs with trace ids; Prometheus metrics),
  i.e. consumable by the investigation tools built in Phase 3.
