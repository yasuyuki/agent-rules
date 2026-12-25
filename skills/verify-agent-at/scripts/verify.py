#!/usr/bin/env python3
"""Run one real agent-at reservation and its resume, and check session_id.

Exit codes: 0 pass, 1 fail, 2 blocked, 3 not-run (--doctor-only).
"""
import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
EXIT = {"pass": 0, "fail": 1, "blocked": 2, "not-run": 3}
EXPECTATIONS = {
    "new": "result.json is cli_success / exit 0 and its session_id is the only "
           "conversation in the agent's own store that holds this run's code word",
    "resume": "a second reservation with --resume session_id records the same "
              "session_id, replies with the code word and extends that conversation",
    "cleanup": "both jobs, their conversations and the scratch directory are gone",
}


class Blocked(Exception):
    pass


class Failed(Exception):
    pass


def run(argv, **kw):
    # Without a stdin, a password or confirmation prompt fails instead of hanging.
    return subprocess.run([str(a) for a in argv], stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                          errors="replace", stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60, **kw)


def agent_home(agent):
    if agent == "claude":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def conversations(agent, scratch, word, since):
    """Map session ID to transcript for the conversations of this run only."""
    if agent == "claude":
        files = agent_home(agent).glob(f"projects/*{scratch.name}/*.jsonl")
    else:
        files = (f for f in agent_home(agent).glob("sessions/*/*/*/rollout-*.jsonl")
                 if f.stat().st_mtime >= since)
    found = {}
    for path in files:
        if word in path.read_text(encoding="utf-8", errors="replace"):
            found[UUID.findall(path.stem)[-1]] = path
    return found


def doctor(args, record):
    app = Path(args.app).resolve()
    if not app.is_file():
        raise Blocked(f"no agent-at executable: {app}")
    cli = shutil.which(args.agent)
    if not cli or not shutil.which("git"):
        raise Blocked(f"{args.agent} and git must be on PATH")
    listed = run([app, "--list"])
    if listed.returncode:
        raise Blocked(f"agent-at --list failed: {listed.stderr.strip()}")
    build = None
    if shutil.which("go"):
        build = [line.strip() for line in run(["go", "version", "-m", app]).stdout.splitlines()
                 if "vcs." in line or "\tmod\t" in line]
    record["target"] = {"app": str(app), "sha256": hashlib.sha256(app.read_bytes()).hexdigest(), "build": build}
    record["runtime"] = {"os": platform.platform(), "python": platform.python_version(),
                         "cli": cli, "cli_version": run([cli, "--version"]).stdout.strip()}
    return app, cli


def reserve(app, args, scratch, extra, jobs, record):
    """Register one job through the public CLI and wait for the OS to run it."""
    at = datetime.now() + timedelta(seconds=args.delay)
    argv = [app, "--persist", "--at", at.strftime("%Y-%m-%dT%H:%M:%S"), "--agent", args.agent, "--cd", scratch, *extra]
    done = run(argv)
    record["commands"].append({"argv": [str(a) for a in argv], "exit": done.returncode})
    job = re.search(r"\b[0-9a-f]{32}\b", done.stdout + done.stderr)
    if job:
        jobs.append(job[0])
    where = re.search(r"(?m)^Private request, .*?result\.json: (.+)$", done.stdout)
    if done.returncode or not job or not where:
        raise Failed(f"registration failed: {done.stderr.strip()}")
    folder = Path(where[1].strip())
    deadline = time.monotonic() + args.delay + args.timeout
    while time.monotonic() < deadline:
        try:
            result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
            return result, (folder / "stdout.log").read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(0.5)
    raise Failed(f"job {job[0]} has no result.json after {args.timeout}s")


def keep(evidence, name, result, stdout):
    (evidence / f"{name}-result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (evidence / f"{name}-stdout.txt").write_text(stdout, encoding="utf-8")


def check(ok, message):
    if not ok:
        raise Failed(message)


def drive(app, args, scratch, word, since, evidence, jobs, record):
    prompt = scratch / "prompt.txt"
    prompt.write_text(f"The code word is {word}. Reply with exactly: ok\n"
                      "If my next message is only the word resume, reply with exactly the code word. Use no tools.\n",
                      encoding="utf-8")
    result, stdout = reserve(app, args, scratch, ["--prompt-file", prompt], jobs, record)
    keep(evidence, "new", result, stdout)
    check((result["kind"], result["exit_code"]) == ("cli_success", 0), f"new job: {result}")
    stored = conversations(args.agent, scratch, word, since)
    record["observed"]["new"] = {"session_id": result.get("session_id"), "stored": sorted(stored)}
    check(len(stored) == 1, f"expected one stored conversation, found {sorted(stored)}")
    session, transcript = next(iter(stored.items()))
    check(result.get("session_id") == session, f"session_id {result.get('session_id')!r}, stored {session!r}")
    size = transcript.stat().st_size

    result, stdout = reserve(app, args, scratch, ["--resume", result["session_id"]], jobs, record)
    keep(evidence, "resume", result, stdout)
    stored = conversations(args.agent, scratch, word, since)
    record["observed"]["resume"] = {"session_id": result.get("session_id"), "stored": sorted(stored),
                                    "code_word_replied": word in stdout,
                                    "bytes_added": transcript.stat().st_size - size}
    check((result["kind"], result["exit_code"]) == ("cli_success", 0), f"resumed job: {result}")
    check(result.get("session_id") == session, f"resume recorded {result.get('session_id')!r}, not {session!r}")
    check(list(stored) == [session], f"resume made another conversation: {sorted(stored)}")
    check(word in stdout and transcript.stat().st_size > size, "resume did not continue the conversation")


def cleanup(app, cli, args, scratch, word, since, jobs):
    """Remove only this run's jobs, conversations and scratch directory."""
    problems = []
    for job in jobs:
        deadline = time.monotonic() + 30
        # result.json appears just before the job releases its lock.
        while (done := run([app, "--remove", job])).returncode and time.monotonic() < deadline:
            time.sleep(1)
        if done.returncode:
            problems.append(f"job {job}: {done.stderr.strip()}")
    listed = run([app, "--list"]).stdout
    problems += [f"job {job} is still listed" for job in jobs if job in listed]
    if args.agent == "claude":
        for session in conversations("claude", scratch, word, since):
            for parent in ("file-history", "session-env"):
                folder = agent_home("claude") / parent / session
                if folder.is_dir():
                    shutil.rmtree(folder, ignore_errors=True)
        for folder in agent_home("claude").glob(f"projects/*{scratch.name}"):
            shutil.rmtree(folder, ignore_errors=True)
    else:
        for session in conversations("codex", scratch, word, since):
            run([cli, "delete", "--force", session])
    problems += [f"conversation {s} remains" for s in conversations(args.agent, scratch, word, since)]
    # Git marks its object files read-only, which Windows refuses to delete.
    for path in scratch.rglob("*"):
        if path.is_file():
            path.chmod(0o600)
    shutil.rmtree(scratch, ignore_errors=True)
    if scratch.exists():
        problems.append(f"scratch directory remains: {scratch}")
    return problems


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--app", required=True, help="agent-at executable to verify")
    p.add_argument("--agent", required=True, choices=["claude", "codex"], help="CLI that the job runs")
    p.add_argument("--evidence", required=True, help="new directory for the record, outside the checkout")
    p.add_argument("--driver", required=True, help="agent or person running this check")
    p.add_argument("--delay", type=int, default=15, help="seconds until each job is due (default 15)")
    p.add_argument("--timeout", type=int, default=180, help="seconds to wait for each result (default 180)")
    p.add_argument("--doctor-only", action="store_true", help="check prerequisites without registering a job")
    args = p.parse_args()

    evidence = Path(args.evidence).resolve()
    if evidence.exists():
        p.error(f"--evidence must not exist yet: {evidence}")
    evidence.mkdir(parents=True)
    record = {"started": datetime.now(timezone.utc).isoformat(), "driver": args.driver, "agent": args.agent,
              "feature": "persistent-session-id", "expectations": EXPECTATIONS, "commands": [], "observed": {},
              "feature_result": "not-run", "cleanup": "nothing created"}
    path = evidence / "record.json"
    problems = []
    try:
        app, cli = doctor(args, record)
        if not args.doctor_only:
            path.write_text(json.dumps(record, indent=2), encoding="utf-8")
            word, since, jobs = "word" + secrets.token_hex(6), time.time() - 2, []
            # Letters, digits and "-" survive Claude's naming of project folders.
            scratch = Path(tempfile.gettempdir()).resolve() / f"agent-at-verify-{secrets.token_hex(8)}"
            scratch.mkdir(mode=0o700)
            try:
                run(["git", "init", "-q", scratch])  # codex exec requires a repository.
                drive(app, args, scratch, word, since, evidence, jobs, record)
                record["feature_result"] = "pass"
            finally:
                problems = cleanup(app, cli, args, scratch, word, since, jobs)
                record["cleanup"] = problems or "ok"
                record["owned"] = {"jobs": jobs, "scratch": str(scratch)}
    except Blocked as e:
        record["feature_result"], record["reason"] = "blocked", str(e)
    except (Failed, KeyError, OSError, subprocess.TimeoutExpired) as e:
        record["feature_result"], record["reason"] = "fail", f"{type(e).__name__}: {e}"
    record["result"] = "fail" if problems else record["feature_result"]
    record["finished"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: record.get(k) for k in ("result", "reason", "observed", "cleanup")}, indent=2))
    print("record:", path)
    return EXIT[record["result"]]


if __name__ == "__main__":
    sys.exit(main())
