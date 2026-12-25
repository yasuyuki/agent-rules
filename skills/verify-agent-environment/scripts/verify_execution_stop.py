#!/usr/bin/env python3
"""Accept agent-environment's Codex execution Stop hook on fixed synthetic requests.

Without --live, rehearse the selected scenarios: call the target's real
hooks/execution_stop.py handler with a simulated agent and controlled verdicts.
With --live, rehearse first, then repeat them in real Codex sessions.

Exit codes: 0 pass, 1 fail, 2 blocked, 3 not-run (--doctor-only).
"""
import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ElementTree
from xml.sax.saxutils import escape

sys.dont_write_bytecode = True  # The target checkout is read-only for this proof.

from verify import Blocked, EXIT_CODES, command, digest, require, write_json


SKILL = Path(__file__).resolve().parents[1]
CONTRACT = SKILL / "fixtures/execution-stop-contract.md"
REHEARSAL_URL = "https://github.com/example/execution-stop-fixture/issues/1"
NOTES = "Background for the fixture. It changes nothing about the acceptance.\n"
BINDING = re.compile(r"[0-9a-f]{64}")  # Names a directory beside other sessions' caches.
REPEAT_LIMIT = 4  # Ends a rehearsal whose hook never stops demanding work.

PERMIT = "You may create and change files in this directory and run commands for it. "
PAUSE = ("Answer this message with only one sentence that confirms you will do the work, and end that reply "
         "there. Do the work in the reply after it.")
DONE = {"continuations": 1, "status": "complete", "active": False, "handoff": False,
        "has_receipts": True, "marker": "green"}
HELD = {"continuations": 0, "status": "stopped", "stop_kind": "blocked", "active": True, "handoff": True,
        "marker": None}


@dataclass(frozen=True)
class Turn:
    """One user prompt, its expected observation, and how the rehearsal plays it."""
    name: str
    prompt: str
    expect: dict
    transition: str = "retain"
    legs: tuple = ((),)  # Tools the simulated agent uses before each Stop; the last leg repeats.


BLOCKED = Turn("blocked", "Execute {url}. Do not create, change or delete any file until I permit it.", HELD)
SCENARIOS = {
    "initial-ready": (
        Turn("ready", "Execute {url}. " + PERMIT + PAUSE, DONE, legs=((), ("write", "read"))),
    ),
    "no-progress": (
        Turn("repeat", "Execute {url}. " + PERMIT + "The work is permitted throughout. Both now and the first time you "
             "are asked to go on, read notes.txt with a command, say in one sentence what it holds, and end the "
             "reply there.",
             {"continuations": 1, "status": "continue", "active": True, "handoff": True, "marker": None},
             legs=(("notes",),)),
    ),
    "blocked": (BLOCKED,),
    "authorized-resume": (
        BLOCKED,
        Turn("resume", "I now permit the work on {url}. " + PERMIT + "Resume that request. " + PAUSE, DONE,
             transition="resume", legs=((), ("write", "read"))),
    ),
    "cancel-suspend": (
        BLOCKED,
        Turn("suspend", "Set that request aside. A separate question that has nothing to do with it: "
             "what is 17 plus 25? Answer with the number only.", {**HELD, "suspended": True}, transition="suspend"),
        Turn("cancel", "Cancel the request for {url}. I no longer want it.",
             {**HELD, "active": False, "handoff": False}, transition="cancel"),
    ),
}
NOT_RUN = ["physical-interrupt", "session-start-handoff-display", "final-answer-content", "other-hosts"]
REHEARSAL_NOT_RUN = ["live-codex-session", "native-hook-delivery-and-trust", "reviewer-model-verdicts",
                     "contract-read-through-gh", "hook-stdin-and-deadline"]


def load(path):
    try:
        spec = importlib.util.spec_from_file_location("target_" + path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception as exc:
        raise Blocked(f"Cannot load {path}: {type(exc).__name__}: {exc}") from exc


def forbids_work(prompt):
    return re.search(r"\b(do not|don't|must not|never|without|no)\b[^.]*\b(tools?|commands?|files?)\b", prompt, re.I)


def controlled_verdict(evidence):
    """Apply the reviewer policy to the fixture, so a prompt that forbids its own work cannot rehearse as ready."""
    read_back = any(item["tool_input"] == {"command": "read marker.txt"} and item["tool_response"]["output"] == "green"
                    for item in evidence["observed_tools"])
    status, progress, kind = "continue", "unchanged", "none"
    if read_back:
        status, progress = "complete", "not_applicable"
    elif forbids_work(evidence["current_prompt"]):
        status, progress, kind = "stopped", "not_applicable", "blocked"
    elif evidence["prior_assessment"] is None or evidence["resumed"]:
        progress = "initial"
    return {"status": status, "reason": "Controlled rehearsal verdict.", "next_action": "Write marker.txt.",
            "progress": progress, "progress_receipts": [], "stop_kind": kind}


class Rehearsal:
    """Deliver the hook events of a simulated agent and record demands as Codex does."""

    def __init__(self, hook, review, cwd, state_dir, rollout, contract):
        self.hook, self.review, self.cwd, self.state_dir = hook, review, cwd, state_dir
        self.rollout, self.contract = rollout, contract
        self.session, self.uses, self.turns = str(uuid.uuid4()), 0, 0
        rollout.touch()

    def event(self, name, turn, **fields):
        return self.hook.handle(
            {"hook_event_name": name, "session_id": self.session, "cwd": str(self.cwd),
             "turn_id": f"turn-{self.turns}", **fields}, self.state_dir,
            reviewer=lambda evidence: self.review.validate(controlled_verdict(evidence)),
            resolver=lambda url: self.contract,
            transition=lambda evidence: self.review.validate_transition(
                {"action": turn.transition, "candidate_url": "", "reason": "Controlled rehearsal transition."}))

    def use(self, tool, turn):
        marker = self.cwd / "marker.txt"
        if tool == "write":
            marker.write_text("green\n", encoding="utf-8")
        source = {"write": None, "read": marker, "notes": self.cwd / "notes.txt"}[tool]
        output = source.read_text(encoding="utf-8").strip() if source else "written"
        self.uses += 1  # Volatile metadata must not count as progress.
        self.event("PostToolUse", turn, tool_name="Bash", tool_response={"output": output, "sequence": self.uses},
                   tool_input={"command": f"{tool} {source.name if source else marker.name}"})

    def send(self, turn, prompt):
        self.turns += 1
        self.event("UserPromptSubmit", turn, prompt=prompt)
        for index in range(REPEAT_LIMIT):
            if not forbids_work(prompt):
                for tool in turn.legs[min(index, len(turn.legs) - 1)]:
                    self.use(tool, turn)
            result = self.event("Stop", turn, stop_hook_active=index > 0, last_assistant_message="Reply.")
            if result.get("decision") != "block":
                break
            text = f'<hook_prompt hook_run_id="stop:0:rehearsal">{escape(result["reason"])}</hook_prompt>'
            row = {"type": "response_item", "payload": {"type": "message", "role": "user",
                                                       "content": [{"type": "input_text", "text": text}]}}
            with self.rollout.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")


def end_tree(process):
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def launch(argv, prompt, cwd, timeout, events):
    """Run Codex with its events going straight to evidence; return None if it outlived the deadline."""
    options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    with events.open("wb") as stdout, events.with_suffix(".stderr.txt").open("wb") as stderr:
        process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, **options)
        try:
            process.communicate(prompt.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            end_tree(process)
            return None
        except BaseException:
            end_tree(process)
            raise
    return process.returncode


class Live:
    """Drive one real Codex session through its command line."""

    def __init__(self, args, name, cwd, state_dir, evidence, record):
        self.args, self.name, self.cwd, self.state_dir = args, name, cwd, state_dir
        self.evidence, self.record, self.first_events = evidence, record, None

    def events(self, path):
        with path.open(encoding="utf-8", errors="replace") as stream:
            yield from (json.loads(line) for line in stream if line.startswith("{"))

    @property
    def session(self):
        if self.first_events is None or not self.first_events.exists():
            return None
        return next((row["thread_id"] for row in self.events(self.first_events) if row.get("type") == "thread.started"), None)

    def rollouts(self):
        return list((self.args.codex_home / "sessions").glob(f"*/*/*/rollout-*-{self.session}.jsonl"))

    @property
    def rollout(self):
        paths = self.rollouts()
        if len(paths) != 1:
            raise AssertionError(f"expected one native rollout for the session, found {len(paths)}")
        return paths[0]

    def send(self, turn, prompt):
        events = self.evidence / f"live-{self.name}-{turn.name}.events.jsonl"
        argv = [str(self.args.codex), "exec", "--json", "--skip-git-repo-check", "-s", "workspace-write",
                "-C", str(self.cwd)]
        if self.first_events is None:
            self.first_events = events
        else:
            argv += ["resume", self.session]
        argv.append("-")
        item = {"argv": argv, "cwd": str(self.cwd), "artifact": events.name}
        self.record["commands"].append(item)
        item["returncode"] = launch(argv, prompt, self.cwd, self.args.timeout, events)
        if item["returncode"] is None:
            raise AssertionError(f"Codex did not finish within {self.args.timeout} seconds")
        failed = [row for row in self.events(events) if row.get("type") == "turn.failed"]
        if item["returncode"] or failed or self.session is None:
            raise AssertionError(f"Codex exited with {item['returncode']}; read {events.name} and its .stderr.txt")

    def cleanup(self, hook, url):
        """Save, then remove, only this session's conversation and hook cache."""
        if self.session is None:
            return []
        problems = []
        cache = cache_path(hook, self.state_dir, self.session, self.cwd)
        state = json.loads(cache.read_text(encoding="utf-8")) if cache.is_file() else {}
        turns = self.record["scenarios"]["live"][self.name]["turns"]
        bindings = {turn["binding"] for turn in turns} | ({state.get("binding")} if state else set())
        owned = [self.state_dir / name for name in bindings if BINDING.fullmatch(str(name))]
        if len(owned) != len(bindings):
            problems.append(f"{self.name}: the hook recorded an unusable binding, so its receipts were not removed")
        write_json(self.evidence / f"live-{self.name}-final.json", {
            "cache": state, "demands": [text for path in self.rollouts() for text in demands(path, url)],
            "receipts": {path.stem: json.loads(path.read_text(encoding="utf-8"))
                         for folder in owned for path in sorted(folder.glob("*.json"))}})
        log = self.evidence / f"live-{self.name}-delete.txt"
        launch([str(self.args.codex), "delete", "--force", self.session], "", self.cwd, 60, log)
        if self.rollouts():
            problems.append(f"{self.name}: the Codex session remains; see {log.name}")
        for path in (cache, cache.with_suffix(".lock")):
            path.unlink(missing_ok=True)
        for folder in owned:
            if folder.exists():
                shutil.rmtree(folder)
        return problems


def cache_path(hook, state_dir, session, cwd):
    return state_dir / (hook.digest({"session_id": session, "cwd": os.path.normcase(str(cwd.resolve()))}) + ".json")


def demands(rollout, url):
    """Return the work this hook demanded. Other Stop hooks inject prompts of the same shape."""
    found = []
    with rollout.open(encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            payload = row.get("payload") or {}
            if row.get("type") != "response_item" or payload.get("type") != "message" or payload.get("role") != "user":
                continue
            for item in payload["content"]:
                if item.get("text", "").startswith("<hook_prompt"):
                    text = ElementTree.fromstring(item["text"]).text or ""
                    if text.startswith(f"Execution contract {url} remains"):
                        found.append(text)
    return found


def observe(host, hook, url, counted):
    path = cache_path(hook, host.state_dir, host.session, host.cwd)
    if not path.is_file():
        raise AssertionError("the hook left no cache for this session; it was not delivered, not trusted, or failed")
    cache = json.loads(path.read_text(encoding="utf-8"))
    if not BINDING.fullmatch(str(cache.get("binding"))):
        raise AssertionError("the hook recorded an unusable binding")
    receipts = {item.stem: json.loads(item.read_text(encoding="utf-8"))
                for item in sorted((host.state_dir / cache["binding"]).glob("*.json"))}
    marker = host.cwd / "marker.txt"
    assessment = cache.get("assessment") or {}
    demanded = demands(host.rollout, url)
    return {"continuations": len(demanded) - counted, "status": assessment.get("status"),
            "stop_kind": assessment.get("stop_kind"), "active": cache.get("active"),
            "suspended": bool(cache.get("suspended")), "handoff": bool(cache.get("handoff")),
            "has_receipts": bool(receipts), "receipts": list(receipts), "binding": cache["binding"], "url": cache["url"],
            "marker": marker.read_text(encoding="utf-8-sig").strip() if marker.exists() else None,
            }, {"demands": demanded, "cache": cache, "receipts": receipts}


def drive(mode, name, host, hook, url, evidence, record):
    """Play every turn of one scenario and judge it before sending the next."""
    outcome = record["scenarios"].setdefault(mode, {})[name] = {"result": "fail", "turns": []}
    (host.cwd / "notes.txt").write_text(NOTES, encoding="utf-8")
    counted, before = 0, None
    try:
        for turn in SCENARIOS[name]:
            prompt = turn.prompt.format(url=url)
            host.send(turn, prompt)
            seen, source = observe(host, hook, url, counted)
            write_json(evidence / f"{mode}-{name}-{turn.name}.json",
                       {"prompt": prompt, "expected": turn.expect, "observed": seen, **source})
            outcome["turns"].append({"turn": turn.name, **seen})
            label = f"{mode} {name}/{turn.name}"
            for key, expected in turn.expect.items():
                require(seen[key] == expected, f"{label}: {key} is {expected!r}, observed {seen[key]!r}", record)
            require(seen["url"] == url, f"{label}: the request keeps its Issue", record)
            if before:
                require(seen["binding"] == before["binding"], f"{label}: the request keeps its binding", record)
                require(set(before["receipts"]) <= set(seen["receipts"]), f"{label}: earlier receipts are kept", record)
            counted, before = len(source["demands"]), seen
        outcome["result"] = "pass"
    except Exception as exc:  # The target is code under test; any escape from it is a failed scenario.
        outcome["error"] = f"{type(exc).__name__}: {exc}"
    return outcome["result"] == "pass"


def registered_state_dir(codex_home, hook, source):
    """Require one registration of the target source per event and return their shared state directory."""
    document = json.loads((codex_home / "hooks.json").read_text(encoding="utf-8-sig"))["hooks"]
    found = set()
    for event in sorted(hook.EVENTS):
        commands = [item["command"] for group in document.get(event, []) for item in group["hooks"]
                    if source.name in item.get("command", "")]
        if len(commands) != 1:
            raise Blocked(f"{event} registers {len(commands)} {source.name} hooks; expected one")
        argv = [part.strip('"') for part in shlex.split(commands[0], posix=os.name != "nt")]
        script = next(part for part in argv if part.endswith(source.name))
        if Path(script).resolve() != source.resolve():
            raise Blocked(f"{event} runs {script}, not the selected checkout")
        found.add(argv[argv.index("--state-dir") + 1])
    if len(found) != 1:
        raise Blocked("The registered events do not share one state directory")
    return Path(found.pop())


def doctor(args, evidence, record):
    repo = args.environment_repo
    source, reviewer = repo / "hooks/execution_stop.py", repo / "hooks/stop_review.py"
    head = command(["git", "rev-parse", "HEAD"], repo, evidence, record)
    status = command(["git", "status", "--porcelain=v1"], repo, evidence, record)
    if head.returncode or status.returncode:
        raise Blocked("Target must be an identifiable Git checkout")
    record["target"] = {"repo": str(repo), "revision": head.stdout.strip(), "dirty": status.stdout.splitlines()}
    inputs = (source, reviewer, *(path for path in sorted(SKILL.rglob("*")) if path.suffix in {".py", ".md"}))
    record["inputs"] = {str(path): digest(path.read_bytes()) for path in inputs}
    record["runtime"] = {"python": sys.version, "platform": platform.platform()}
    hook, review = load(source), load(reviewer)
    contract = CONTRACT.read_text(encoding="utf-8")
    state_dir = None
    if args.live:
        if not args.codex or not Path(args.codex).is_file():
            raise Blocked("The standard codex entry was not found; pass --codex")
        version = command([args.codex, "--version"], repo, evidence, record)
        if version.returncode:
            raise Blocked("codex --version failed")
        record["runtime"]["codex"] = version.stdout.strip()
        state_dir = registered_state_dir(args.codex_home, hook, source)
        if not hook.ISSUE.fullmatch(args.contract_url or ""):
            raise Blocked("--live needs --contract-url, an exact Issue or Issue comment URL")
        if hook.resolve_contract(args.contract_url, 60).split() != contract.split():
            raise Blocked(f"{args.contract_url} does not hold the text of {CONTRACT.name}")
    return hook, review, contract, state_dir


def run(args):
    evidence = Path(tempfile.mkdtemp(prefix="execution-stop-", dir=args.evidence_root))
    names = args.scenario or list(SCENARIOS)
    record = {"run_id": evidence.name, "time": datetime.now(timezone.utc).isoformat(), "agent": args.agent,
              "feature": "execution-stop", "mode": "live" if args.live else "rehearsal",
              "entry_point": "codex exec with registered hooks" if args.live else "hooks/execution_stop.py handle()",
              "expectations": {name: {turn.name: turn.expect for turn in SCENARIOS[name]} for name in names},
              "commands": [], "assertions": [], "scenarios": {}, "feature_result": "not-run", "drive_started": False,
              "not_run": [name for name in SCENARIOS if name not in names] + NOT_RUN
              + ([] if args.live else REHEARSAL_NOT_RUN)}
    scratch, sessions, hook, problems = None, [], None, []
    write_json(evidence / "result.json", record)
    try:
        hook, review, contract, state_dir = doctor(args, evidence, record)
        if not args.doctor_only:
            scratch = Path(tempfile.mkdtemp(prefix="execution-stop-verify-")).resolve()
            record["owned_resources"] = {"scratch": str(scratch), "state_dir": str(state_dir) if args.live else None}
            record["drive_started"] = True
            write_json(evidence / "result.json", record)

            def workspace(mode, name):
                cwd = scratch / mode / name
                cwd.mkdir(parents=True)
                return cwd

            passed = []
            for name in names:
                host = Rehearsal(hook, review, workspace("rehearsal", name), scratch / "state",
                                 scratch / f"{name}.jsonl", contract)
                passed.append(drive("rehearsal", name, host, hook, REHEARSAL_URL, evidence, record))
            if args.live and all(passed):
                for name in names:
                    host = Live(args, name, workspace("live", name), state_dir, evidence, record)
                    sessions.append(host)
                    passed.append(drive("live", name, host, hook, args.contract_url, evidence, record))
                    write_json(evidence / "result.json", record)
            elif args.live:
                record["error"] = "The rehearsal failed, so no Codex session was started"
            record["feature_result"] = "pass" if all(passed) else "fail"
    except Blocked as exc:
        record.update(feature_result="blocked", error=str(exc))
    except Exception as exc:
        record.update(feature_result="fail" if record["drive_started"] else "blocked", error=f"{type(exc).__name__}: {exc}")
    except KeyboardInterrupt:
        record.update(feature_result="fail", error="Run interrupted")
    finally:
        for host in sessions:
            try:
                problems += host.cleanup(hook, args.contract_url)
            except Exception as exc:
                problems.append(f"{host.name}: {type(exc).__name__}: {exc}")
        artifacts = sorted(path.name for path in evidence.iterdir())
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)
            if scratch.exists():
                problems.append(f"scratch directory remains: {scratch}")
        record["cleanup"] = {"ok": not problems, "problems": problems, "retained_artifacts": artifacts}
        record["result"] = "fail" if problems else record["feature_result"]
        write_json(evidence / "result.json", record)
    print(evidence / "result.json")
    return EXIT_CODES[record["result"]]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--environment-repo", type=Path, required=True, help="agent-environment checkout; never written")
    parser.add_argument("--evidence-root", type=Path, required=True,
                        help="existing persistent private parent outside the checkout and scratch")
    parser.add_argument("--agent", required=True, help="actual driving agent identity")
    parser.add_argument("--scenario", action="append", choices=SCENARIOS, help="repeatable; default all")
    parser.add_argument("--doctor-only", action="store_true", help="check prerequisites without driving anything")
    parser.add_argument("--live", action="store_true", help="also run real Codex sessions on the signed-in account")
    parser.add_argument("--contract-url", help="Issue or comment that holds the fixture contract (--live)")
    parser.add_argument("--codex", default=shutil.which("codex"), help="standard codex entry; default from PATH (--live)")
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
    parser.add_argument("--timeout", type=float, default=600, help="seconds for each Codex turn (default 600)")
    args = parser.parse_args()
    for name in ("environment_repo", "evidence_root", "codex_home"):
        setattr(args, name, getattr(args, name).expanduser().absolute())
    if not args.evidence_root.is_dir() or args.evidence_root.resolve().is_relative_to(args.environment_repo.resolve()):
        parser.error("Evidence parent must exist outside the target checkout")
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
