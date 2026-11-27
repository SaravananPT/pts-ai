# OpsPilot AI — Résumé Bullets

Honest, measured, and defensible in interview. Swap the exact numbers for the
latest `benchmarks/report.json` before using.

## Concise (pick 2–3)

- Built **OpsPilot AI**, an AIOps platform that investigates distributed
  microservice incidents and runs a **safe, approval-gated auto-remediation loop**
  (diagnose → authorize → human-approve → execute → verify recovery).

- Implemented and **benchmarked four execution architectures** (deterministic,
  single LLM agent, sequential multi-agent, and a parallel **LangGraph** graph
  with a critic) plus an **adaptive router** — achieving **100% root-cause
  accuracy at ~⅓ the latency and cost** of an always-on LLM agent by escalating
  to the LLM only when cheap deterministic logic is unconfident.

- Demonstrated with data that **"more agents" is not automatically better**: the
  most complex architecture was the most expensive with no accuracy gain on
  simple incidents — informing a cost-aware routing strategy.

- Engineered a **provider-independent LLM layer** (LiteLLM behind an abstraction;
  Gemini/Anthropic/OpenAI/Groq/Bedrock/mock selectable by env) with retries,
  rate-limiting, and token/cost tracking — provider swap is a one-line config change.

- Enforced agent safety via **deterministic authorization outside the LLM**
  (allow-list), human-in-the-loop approval, a least-privilege executor, and
  recovery verification from independent telemetry.

## Detail bullets (STAR-ready)

- **Situation/Task:** answer, with evidence, when agentic AI beats deterministic
  automation for incident response.
- **Action:** built a reproducible benchmark — a fault-injecting microservice
  simulator (FastAPI, Prometheus metrics, structured logs, trace propagation) and
  labeled incident scenarios with known root causes; ran V1–V4 + router under
  identical conditions with repeated trials for nondeterminism.
- **Result (measured):** V1 deterministic 66 ms/$0 but failed "soft degradation"
  incidents; LLM architectures solved them; the adaptive router matched LLM
  accuracy (100%) at ~1.2 s and ~$0.0016/incident — ~3× cheaper/faster than
  always-LLM.

## Engineering craft (shows rigor)

- Python 3.12, `uv`, **mypy strict + Ruff clean, 110+ tests, CI (GitHub Actions)**;
  all tests run offline against a mock LLM (no keys/cost in CI).
- Five **Architecture Decision Records** documenting every significant trade-off.
- Local-first on an 8 GB machine (Docker via Colima, memory-capped containers).

> Integrity note: every metric here is reproducible from this repo. Do not inflate.
