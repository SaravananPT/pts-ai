# OpsPilot AI — Microservice Simulation

A deliberately breakable, lightweight e-commerce microservice environment. It
exists so the OpsPilot agents (later phases) investigate **real telemetry** from
**real failures**, not hardcoded incident responses.

## Topology

```
client → api-gateway → order-service → payment-service → (external provider sim)
```

All three services run the **same image** (`opspilot_sim`), configured entirely
by environment variables — one codebase, three roles. Each service:

- serves a business endpoint and calls its downstream dependencies (trace-id
  propagated across the chain);
- exposes `GET /health`, `GET /ready`, `GET /metrics` (Prometheus);
- emits structured JSON logs to stdout;
- accepts runtime **fault injection** via `POST /_control/fault`.

## Fault types

`latency`, `error` (probabilistic 5xx), `cpu` (busy spin), `memory` (retained
growth), `crash` (process exit). Faults are how incidents are created on demand.

## Run it

```bash
make sim-up        # build + start the 3 services (docker compose)
make sim-smoke     # drive a healthy checkout through the chain
make sim-scenario SCENARIO=payment-latency-cascade   # inject an incident
make sim-down      # stop everything
```

Each container is memory-capped (256 MB) to stay within an 8 GB host budget.

## Scenarios

`scenarios/*.yaml` define labeled incidents: what fault is injected where, the
**known root cause**, and expected symptoms. These are the ground-truth answer
key for benchmarking the four architectures (see `docs/EVALUATION.md`).
