"""Final live benchmark campaign: plan, scheduler tick, progress, launchd control.

A user LaunchAgent runs ``tick`` every hour at :45 local time. Each tick:

1. takes an exclusive, non-blocking ``fcntl`` lock (no overlapping runs; the OS
   releases it if the process dies);
2. exits if paused, if a stop was requested, or if the campaign is complete
   (then it also disables its own LaunchAgent);
3. verifies the configuration freeze (same code, prompts, thresholds, evaluator
   and datasets for every run) and network reachability;
4. exits if today's (Pacific) quota budget is spent;
5. starts the two A2A specialist agents as host processes when the next step
   needs them, waits until both Agent Cards answer, runs the next unfinished
   step(s) from the durable checkpoint, then stops the agents it started.

Hourly ticks give the "~15 minutes after the midnight-PT reset" start (13:45 IST
in winter, 12:45 IST in summer) without encoding the offset, and catch up after
sleep: launchd runs a missed calendar job once on wake. Nothing runs while the
Mac is asleep or off.

Credentials: the Gemini key is read by ``config/settings.py`` from the project's
gitignored ``.env``; it is never in the plist, argv or logs. The A2A JWT secret
is random per tick and passed only through child-process environments.

    uv run python -m opspilot_ai.evaluation.campaign status|tick|pause|resume|stop|install|uninstall
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import plistlib
import secrets
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from opspilot_ai.evaluation.live_batch import LIVE, ROOT, WORST_CASE, out_dir

PT = ZoneInfo("America/Los_Angeles")
LABEL = "com.opspilot.benchmark"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
LOCK = LIVE / "campaign.lock"
PAUSED = LIVE / "PAUSED"
STOP = LIVE / "STOP"
COMPLETE = LIVE / "COMPLETE"
PROGRESS_JSON = LIVE / "progress.json"
PROGRESS_MD = LIVE / "PROGRESS.md"
LOGS = LIVE / "logs"
QUOTA_DB = LIVE / "quota.db"
DAILY_CAP = 480  # 500 RPD free tier minus a 20-request safety buffer
# Hard ceiling on ACTUAL campaign attempts, as approved (9,714). The sum of the
# per-step worst cases is 9,774 (an earlier estimate mis-added two lines), so the
# runner caps each step at whatever remains under this ceiling.
APPROVED_CEILING = 9714
AGENT_PORTS = {"telemetry": 41241, "dependency": 41242}
AGENT_PIDS = LIVE / "agent.pids"
A2A_ARCHS = {"v5", "v5e", "router_e5"}
HISTORICAL = ["llm_single", "v2", "v3", "v4", "v5", "router", "router4", "router_multi"]
ENHANCED = ["v4e", "v5e", "router_e", "router_e5"]
# Expected attempts per case (observed means where measured; otherwise the
# historical 47-case means; routers from their escalation rates). For progress
# estimates only; budgets use WORST_CASE.
EXPECTED = {
    "llm_single": 1.0,
    "v2": 5.86,
    "v3": 2.0,
    "v4": 4.0,
    "v5": 4.0,
    "v4e": 3.69,
    "v5e": 3.78,
    "router": 2.4,
    "router4": 1.6,
    "router_multi": 1.2,
    "router_e": 1.09,
    "router_e5": 1.1,
}


@dataclass(frozen=True)
class Step:
    split: str
    run: int
    archs: tuple[str, ...]

    @property
    def key(self) -> str:
        return f"{self.split}_run{self.run}:{','.join(self.archs)}"

    @property
    def budget(self) -> int:
        """This step's worst case, on top of what the run directory already used."""
        return 54 * sum(WORST_CASE[a] for a in self.archs)


# Dev runs and the enhanced repeats first; the frozen held-out run last.
PLAN: tuple[Step, ...] = (
    Step("dev", 1, ("v5e", "router_e5")),
    Step("dev", 1, tuple(HISTORICAL)),
    Step("dev", 2, tuple(ENHANCED)),
    Step("dev", 3, tuple(ENHANCED)),
    Step("heldout", 1, tuple(ENHANCED + HISTORICAL)),
)


def _log(msg: str) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    with (LOGS / f"{datetime.now(PT).strftime('%Y-%m-%d')}-PT.log").open("a") as fh:
        fh.write(line + "\n")
    print(line, flush=True)


def _stored_names(archs: tuple[str, ...]) -> dict[str, str]:
    from opspilot_ai.architectures.registry import build_architecture
    from opspilot_ai.evaluation.devops_catalog import FixtureTelemetry
    from opspilot_ai.evaluation.split_catalog import build_split

    case = build_split("dev")[0]
    return {a: build_architecture(a, telemetry=FixtureTelemetry(case)).name for a in archs}


def step_progress(step: Step) -> dict[str, Any]:
    from opspilot_ai.evaluation.live_batch import MAX_CASE_FAILURES, failure_counts
    from opspilot_ai.evaluation.live_store import LiveResultStore
    from opspilot_ai.evaluation.split_catalog import build_split

    out = out_dir(step.split, step.run)
    store = LiveResultStore(out / "outcomes.jsonl")
    fails = failure_counts(out)
    ids = [c.id for c in build_split(step.split)]
    names = _stored_names(step.archs)
    per_arch: dict[str, Any] = {}
    remaining_expected = 0.0
    for a, name in names.items():
        done = sum(store.is_done(name, cid) for cid in ids)
        abandoned = sum(
            1
            for cid in ids
            if not store.is_done(name, cid) and fails.get((name, cid), 0) >= MAX_CASE_FAILURES
        )
        left = len(ids) - done - abandoned
        remaining_expected += left * EXPECTED[a]
        per_arch[a] = {"completed": done, "abandoned": abandoned, "remaining": left}
    return {
        "step": step.key,
        "complete": all(v["remaining"] == 0 for v in per_arch.values()),
        "architectures": per_arch,
        "remaining_expected_calls": round(remaining_expected),
    }


def _gate() -> Any:
    from opspilot_ai.llm.quota_gate import QuotaGate

    return QuotaGate(QUOTA_DB, daily_cap=DAILY_CAP)


def next_reset() -> datetime:
    now = datetime.now(PT)
    return (now + timedelta(days=1)).replace(hour=0, minute=15, second=0, microsecond=0)


def write_progress(blocker: str | None = None, current: str | None = None) -> dict[str, Any]:
    steps = [step_progress(s) for s in PLAN]
    gate = _gate()
    summary = gate.summary()
    days: dict[str, Any] = summary["by_pacific_day"]
    totals = {"attempts": 0, "ok": 0, "failed": 0, "in_tokens": 0, "out_tokens": 0}
    for per_src in days.values():
        for src, v in per_src.items():
            if src.startswith("pre-campaign"):
                continue  # a conservative quota reservation, not a provider call
            for k in totals:
                totals[k] += int(v[k])
    remaining = sum(s["remaining_expected_calls"] for s in steps)
    cost = 0.0
    try:
        from opspilot_ai.architectures.langchain_model import estimate_cost

        cost = estimate_cost(
            "gemini/gemini-flash-lite-latest", totals["in_tokens"], totals["out_tokens"]
        )
    except Exception:
        cost = 0.0
    status = {
        "updated": datetime.now().isoformat(timespec="seconds"),
        "pacific_day": datetime.now(PT).strftime("%Y-%m-%d"),
        "current": current,
        "complete": COMPLETE.exists(),
        "paused": PAUSED.exists(),
        "blocker": blocker,
        "steps": steps,
        "steps_complete": sum(s["complete"] for s in steps),
        "steps_total": len(steps),
        "campaign_calls_total": totals,
        "calls_today": gate.used_today(),
        "remaining_today": gate.remaining_today(),
        "daily_cap": DAILY_CAP,
        "remaining_expected_calls": remaining,
        "estimated_remaining_quota_windows": round(remaining / DAILY_CAP, 1),
        "estimated_list_price_usd": round(cost, 4),
        "actual_financial_cost": "₹0: free tier, no billing account (user-verified in AI Studio)",
        "next_effective_window": next_reset().isoformat(),
        "launchagent_installed": PLIST.exists(),
        "quota_ledger_by_pacific_day": days,
    }
    LIVE.mkdir(parents=True, exist_ok=True)
    PROGRESS_JSON.write_text(json.dumps(status, indent=2, sort_keys=True) + "\n")
    lines = [
        "# Live benchmark campaign: progress",
        "",
        f"Updated {status['updated']} (Pacific day {status['pacific_day']}).",
        f"Complete: {status['complete']} · paused: {status['paused']} · "
        f"blocker: {blocker or 'none'}",
        f"Calls today: {status['calls_today']}/{DAILY_CAP} · campaign total: {totals['attempts']} "
        f"({totals['ok']} ok, {totals['failed']} failed) · tokens in/out: "
        f"{totals['in_tokens']}/{totals['out_tokens']}",
        f"Remaining (expected): {remaining} calls ≈ {status['estimated_remaining_quota_windows']} "
        f"quota windows · next window from {status['next_effective_window']}",
        "",
        "| Step | Complete | Architectures (done / abandoned / remaining) |",
        "|---|---|---|",
    ]
    for s in steps:
        archs = ", ".join(
            f"{a} {v['completed']}/{v['abandoned']}/{v['remaining']}"
            for a, v in s["architectures"].items()
        )
        lines.append(f"| `{s['step']}` | {'✅' if s['complete'] else '⏳'} | {archs} |")
    PROGRESS_MD.write_text("\n".join(lines) + "\n")
    return status


@contextmanager
def _lock() -> Iterator[bool]:
    LIVE.mkdir(parents=True, exist_ok=True)
    fh = LOCK.open("w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        yield False
        return
    try:
        fh.write(str(os.getpid()))
        fh.flush()
        yield True
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def _network_ok() -> bool:
    try:
        socket.create_connection(("generativelanguage.googleapis.com", 443), timeout=5).close()
        return True
    except OSError:
        return False


def _campaign_env(secret: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "OPSPILOT_LLM__QUOTA_DB": str(QUOTA_DB),
            "OPSPILOT_LLM__QUOTA_DAILY_CAP": str(DAILY_CAP),
            "OPSPILOT_LLM__QUOTA_RPM": "12",
            "OPSPILOT_LLM__QUOTA_MIN_INTERVAL_S": "5",
            "OPSPILOT_LLM__QUOTA_INPUT_TPM": "200000",
            "OPSPILOT_LLM__MAX_RETRIES": "2",
            "OPSPILOT_LLM__RETRY_BASE_DELAY": "2",
            "OPSPILOT_LLM__RETRY_MAX_DELAY": "60",
            "OPSPILOT_A2A__JWT_SECRET": secret,
            "OPSPILOT_A2A__REPLAY_DB": str(LIVE / "replay.db"),
            "OPSPILOT_A2A__MAX_RETRIES": "0",
            "OPSPILOT_A2A__REQUEST_TIMEOUT_SECONDS": "180",
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        }
    )
    return env


def _agent_ready(port: int) -> bool:
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{port}/.well-known/agent-card.json", timeout=3
        ) as r:
            return int(r.status) == 200
    except OSError:
        return False


@contextmanager
def _agents(env: dict[str, str]) -> Iterator[list[subprocess.Popen[bytes]]]:
    procs: list[subprocess.Popen[bytes]] = []
    LOGS.mkdir(parents=True, exist_ok=True)
    reap_stale_agents()
    for role, port in AGENT_PORTS.items():
        if _agent_ready(port):
            raise RuntimeError(f"port {port} already serves an agent not started by this tick")
        agent_env = env | {
            "OPSPILOT_A2A__ROLE": role,
            "OPSPILOT_A2A__HOST": "127.0.0.1",
            "OPSPILOT_A2A__PORT": str(port),
            "OPSPILOT_A2A__ADVERTISE_HOST": "127.0.0.1",
            "OPSPILOT_LLM__QUOTA_SOURCE": f"agent-{role}",
        }
        log = (LOGS / f"agent-{role}-{datetime.now(PT).strftime('%Y-%m-%d')}-PT.log").open("a")
        procs.append(
            subprocess.Popen(
                [sys.executable, "-m", "opspilot_ai.a2a"],
                cwd=ROOT,
                env=agent_env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        )
    AGENT_PIDS.write_text("\n".join(str(p.pid) for p in procs) + "\n")
    try:
        deadline = time.time() + 90
        while not all(_agent_ready(p) for p in AGENT_PORTS.values()):
            if time.time() > deadline or any(p.poll() is not None for p in procs):
                raise RuntimeError("A2A agents did not become ready")
            time.sleep(1)
        _log("agents ready on " + ", ".join(str(p) for p in AGENT_PORTS.values()))
        yield procs
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(20)
            except subprocess.TimeoutExpired:
                p.kill()
        AGENT_PIDS.unlink(missing_ok=True)
        _log("agents stopped")


def reap_stale_agents() -> None:
    """Stop agents a previous, hard-killed tick left behind. Only PIDs this
    campaign recorded, and only if they are still OpsPilot A2A agents."""
    if not AGENT_PIDS.exists():
        return
    for line in AGENT_PIDS.read_text().split():
        pid = int(line)
        cmd = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True
        )
        if "opspilot_ai.a2a" in cmd.stdout:
            os.kill(pid, 15)
            _log(f"stopped stale agent pid {pid} from an interrupted tick")
    AGENT_PIDS.unlink(missing_ok=True)
    time.sleep(2)


def _on_sigterm(_sig: int, _frame: Any) -> None:
    # launchd unload / logout: unwind normally so context managers stop the
    # agents; completed cases are already checkpointed.
    STOP.write_text("sigterm\n")
    raise SystemExit(143)


def _apply_env(env: dict[str, str]) -> None:
    from opspilot_ai.config.settings import get_settings

    for k, v in env.items():
        if k.startswith(("OPSPILOT_", "LITELLM_")):
            os.environ[k] = v
    get_settings.cache_clear()


def tick() -> int:
    from opspilot_ai.evaluation.freeze import verify_freeze
    from opspilot_ai.evaluation.live_batch import run_batch

    with _lock() as got:
        if not got:
            print("another campaign process holds the lock; exiting")
            return 0
        if COMPLETE.exists():
            disable_schedule()
            return 0
        if PAUSED.exists():
            _log("paused; not running")
            write_progress()
            return 0
        STOP.unlink(missing_ok=True)
        problems = verify_freeze()
        if problems:
            _log(f"BLOCKER: configuration freeze mismatch ({len(problems)}): {problems[:3]}")
            write_progress(blocker="configuration freeze mismatch; see logs")
            return 1
        if not _network_ok():
            _log("network unavailable; will retry next tick")
            write_progress(blocker="network unavailable (transient)")
            return 0
        gate = _gate()
        for step in PLAN:
            prog = step_progress(step)
            if prog["complete"]:
                continue
            need = max(WORST_CASE[a] for a in step.archs)
            if gate.remaining_today() < need:
                _log(f"daily budget spent ({gate.used_today()}/{DAILY_CAP}); waiting for reset")
                write_progress(current=step.key)
                return 0
            secret = secrets.token_urlsafe(48)
            env = _campaign_env(secret)
            _apply_env(env)
            used_before = gate.used_today()
            _log(f"step {step.key}: start (today {used_before}/{DAILY_CAP})")
            write_progress(current=step.key)
            run_dir = out_dir(step.split, step.run)
            ledger_now = (
                json.loads((run_dir / "ledger.json").read_text())["attempts"]
                if (run_dir / "ledger.json").exists()
                else 0
            )
            remaining_worst = 0
            for a, v in prog["architectures"].items():
                remaining_worst += v["remaining"] * WORST_CASE[a]

            total_used = int(gate.summary_total()) - gate.reserved_placeholders()
            allowance = APPROVED_CEILING - total_used
            if allowance < need:
                _log(f"BLOCKER: approved ceiling reached ({total_used}/{APPROVED_CEILING})")
                write_progress(blocker="approved call ceiling reached", current=step.key)
                return 1
            cap_now = ledger_now + min(remaining_worst, allowance)

            async def go(s: Step = step, cap: int = cap_now) -> int:
                return await run_batch(list(s.archs), cap, split=s.split, run=s.run, stop_file=STOP)

            try:
                if A2A_ARCHS & set(step.archs):
                    with _agents(env):
                        asyncio.run(go())
                else:
                    asyncio.run(go())
            except Exception as exc:  # recorded; the next tick resumes from checkpoint
                _log(f"step {step.key}: error {type(exc).__name__}: {str(exc)[:200]}")
                write_progress(blocker=f"{type(exc).__name__} (transient?)", current=step.key)
                return 1
            _log(f"step {step.key}: used {gate.used_today() - used_before} attempts this tick")
            if STOP.exists():
                _log("stopped on request")
                write_progress(current=step.key)
                return 0
            if not step_progress(step)["complete"]:
                write_progress(current=step.key)
                return 0  # quota, budget or provider stop: resume next tick
        COMPLETE.write_text(datetime.now().isoformat() + "\n")
        _log("ALL STEPS COMPLETE: writing reports and disabling the schedule")
        finalize()
        write_progress()
        disable_schedule()
        return 0


def finalize() -> None:
    from opspilot_ai.evaluation.live_analysis import analyse
    from opspilot_ai.evaluation.live_batch import all_runs, write_report

    for split, _run, d in all_runs():
        write_report(d, split)
    analyse()


# --- launchd ------------------------------------------------------------------
def plist_dict(uv: str) -> dict[str, Any]:
    return {
        "Label": LABEL,
        "ProgramArguments": [
            uv,
            "run",
            "--project",
            str(ROOT),
            "python",
            "-m",
            "opspilot_ai.evaluation.campaign",
            "tick",
        ],
        "WorkingDirectory": str(ROOT),
        # Hourly at :45 local time: covers midnight PT + 15 min in both PST and PDT,
        # and launchd fires a missed calendar job once after wake.
        "StartCalendarInterval": {"Minute": 45},
        "RunAtLoad": False,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "Nice": 5,
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin:" + str(Path(uv).parent)},
        "StandardOutPath": str(LOGS / "launchd.out.log"),
        "StandardErrorPath": str(LOGS / "launchd.err.log"),
    }


def install(uv: str) -> None:
    LOGS.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plistlib.dumps(plist_dict(uv)))
    uid = os.getuid()
    subprocess.run(["launchctl", "bootout", f"gui/{uid}/{LABEL}"], capture_output=True)
    subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(PLIST)], check=True)
    print(f"installed {PLIST}")


def disable_schedule() -> None:
    if PLIST.exists():
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
        _log("LaunchAgent unloaded (campaign complete); plist kept for the record")


def uninstall() -> None:
    subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], capture_output=True)
    PLIST.unlink(missing_ok=True)
    print("uninstalled")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument(
        "cmd",
        choices=("status", "tick", "pause", "resume", "stop", "install", "uninstall", "finalize"),
    )
    p.add_argument("--uv", default=None, help="absolute path to uv (install)")
    a = p.parse_args()
    if a.cmd == "tick":
        import signal

        signal.signal(signal.SIGTERM, _on_sigterm)
        return tick()
    if a.cmd == "pause":
        PAUSED.parent.mkdir(parents=True, exist_ok=True)
        PAUSED.write_text("paused\n")
    elif a.cmd == "resume":
        PAUSED.unlink(missing_ok=True)
    elif a.cmd == "stop":
        STOP.parent.mkdir(parents=True, exist_ok=True)
        STOP.write_text("stop\n")
        print("stop requested: the active run exits after its current case")
    elif a.cmd == "install":
        install(
            a.uv or subprocess.run(["which", "uv"], capture_output=True, text=True).stdout.strip()
        )
    elif a.cmd == "uninstall":
        uninstall()
    elif a.cmd == "finalize":
        finalize()
    s = write_progress()
    print(PROGRESS_MD.read_text())
    loaded = (
        subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{LABEL}"], capture_output=True
        ).returncode
        == 0
    )
    print(f"LaunchAgent loaded: {loaded} · plist: {s['launchagent_installed']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
