# 14. Docker OOM debugging (V5 A2A containers). Status: fixed and verified (offline mock); live-Gemini in container not re-measured

**Problem (reproduced).** A V5 specialist container died on its **first** A2A
task, and the failure was invisible.

## Symptom → evidence → root cause

1. **Symptom.** The first delegation failed with a connection error; the next
   call worked. It looked flaky.
2. **Evidence.**
   - `docker inspect` → `ExitCode 137`, `OOMKilled=true`.
   - `restart: unless-stopped` had restarted it, and the restarted container
     reported exit 0. **The restart policy masked the OOM.**
3. **Measurement.**
   - At `mem_limit: 320m` the agent idled at 276–283 MiB, so only about 40 MiB
     of headroom.
   - In the image, `import litellm` alone is **about 210 MiB RSS**.
   - The first task's allocations (LLM client, prompt, response) crossed the cap.
4. **Not isolated.** Exactly which allocation on the live path crossed 320 MiB
   is unknown; TLS and HTTP client setup measured about 3 MiB. Stated as unknown,
   not guessed.

## Fix

- `mem_limit: 512m` (≥1.5× the measured peak). `restart: "no"`, so a crash is
  visible.
- The image dependencies were re-locked to `uv.lock` (they had drifted).
- Compose builds the image **once**: a parallel double build had filled the
  host disk.
- Non-root user and healthchecks.

## Verification (offline mock model, real LiteLLM code path)

| Check | Result |
|---|---|
| Soak: 100 sequential + 20 concurrent per agent | **240/240**, 0 transport errors, p50 36.6/34.9 ms, p95 610/577 ms |
| Peak cgroup memory (`memory.peak`) | 301 / 292 MiB in the soak |
| 30-minute watch (60 samples, a soak every 5 minutes) | all healthy, 0 restarts, no OOM, 6/6 soaks passed, **peak 311 / 309 MiB** of 512 |
| API container (`make api-container-smoke`) | 262.8 MiB of 512 MiB; SIGTERM → clean shutdown (exit 143) |

**A related finding.** With the agent's default 15-RPM limiter on, the mock
soak completed 37/40 (3 timeouts): the limiter queued requests past the 20 s
client timeout. So the agent RPM budget must match the orchestrator's timeout.
That is a configuration constraint, recorded rather than hidden.

## Configuration

| Setting | Value | Class |
|---|---|---|
| Model weights | none | Learned: not applicable |
| `mem_limit` (agents / API) | 512m / 512m | Operational configuration |
| `cpus` (API) | 0.75 | Operational configuration |
| `restart` | `"no"` | Operational configuration (observability of failure) |
| `stop_grace_period` / uvicorn `timeout_graceful_shutdown` | 15 s / 10 s | Operational configuration |
| `A2A_AGENT_RPM` | 5 by default; 0 for the soak | Inference/API configuration |

## How to debug it again (commands)

```bash
docker inspect -f '{{.State.ExitCode}} {{.State.OOMKilled}} {{.RestartCount}}' <c>
docker exec <c> cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/memory.current
docker events --filter event=oom --filter event=die
uv run python scripts/a2a_soak.py --sequential 100 --concurrent 20
```

## Interview Q&A

- **Why was the restart policy harmful?** It turned a deterministic OOM into
  apparent flakiness. Make the crash loud first, then decide on restart policy
  with alerting on `RestartCount`.
- **Why 512 MiB, not 1 GiB?** The measured peak is 311 MiB, and 512 MiB gives
  about 1.6×. Two agents plus the API must fit in Colima's 3 GB on an 8 GB M1.
- **Exit 137 vs 143?** 137 = SIGKILL (OOM killer or a forced kill); 143 =
  SIGTERM, a graceful stop. The API's 143 on `docker stop` is the expected
  graceful shutdown.
