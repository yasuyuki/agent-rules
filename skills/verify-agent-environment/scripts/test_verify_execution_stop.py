import argparse
import contextlib
import dataclasses
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import verify_execution_stop as verify


# A stand-in with the target's interface. FAULT breaks one behavior at a time.
HOOK = '''
import hashlib, json, os, re
from pathlib import Path

FAULT = "none"
EVENTS = {"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "Interrupt"}
ISSUE = re.compile(r"https://github\\.com/[\\w.-]+/[\\w.-]+/issues/\\d+(?:#issuecomment-\\d+)?")

def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

def resolve_contract(url, timeout):
    return Path(__file__).with_name("published.txt").read_text(encoding="utf-8")

def handle(event, state_dir, *, reviewer, resolver, transition=None):
    kind = event["hook_event_name"]
    identity = {"session_id": event["session_id"], "cwd": os.path.normcase(str(Path(event["cwd"]).resolve()))}
    path = state_dir / (digest(identity) + ".json")
    state = json.loads(path.read_text()) if path.exists() else None
    if state is None:
        state = {"url": ISSUE.search(event["prompt"])[0], "binding": digest([identity, event["prompt"]]),
                 "active": True, "suspended": False, "handoff": "", "asked": 0, "resumed": False, "assessment": None}
        if FAULT == "unusable-binding":
            state["binding"] = ""
        (state_dir / state["binding"]).mkdir(parents=True, exist_ok=True)
        path.with_suffix(".lock").touch()
        action = "retain"
    elif kind == "UserPromptSubmit":
        action = transition({})["action"]
    answer = {}
    receipts = sorted((state_dir / state["binding"]).glob("*.json"))
    if kind == "UserPromptSubmit":
        state["prompt"] = event["prompt"]
        if action == "cancel" and FAULT != "cancel-keeps-request":
            state.update(active=False, handoff="")
        elif action == "suspend" and FAULT != "suspend-ignored":
            state.update(suspended=True)
        elif action == "resume":
            state.update(suspended=False, handoff="", resumed=FAULT != "resume-ignored")
            if FAULT == "resume-rebinds":
                state["binding"] = digest(event["prompt"])
                (state_dir / state["binding"]).mkdir()
            if FAULT == "resume-drops-issue":
                state["url"] = "https://github.com/example/other/issues/2"
    elif kind == "PostToolUse":
        receipt = {name: event[name] for name in ("tool_name", "tool_input", "tool_response")}
        (state_dir / state["binding"] / (digest(receipt) + ".json")).write_text(json.dumps(receipt))
    elif state["active"] and not state["suspended"]:
        verdict = reviewer({"observed_tools": [json.loads(item.read_text()) for item in receipts],
                            "current_prompt": state["prompt"], "prior_assessment": state["assessment"],
                            "resumed": state["resumed"]})
        ready = verdict["progress"] == "initial" or state["resumed"]
        state.update(assessment=verdict, resumed=False)
        demand = verdict["status"] == "continue" and ready
        demand = {"never-demands": False, "demands-without-progress": verdict["status"] == "continue",
                  "demands-while-blocked": verdict["status"] != "complete"}.get(FAULT, demand)
        if verdict["status"] == "complete":
            state["active"] = False
        elif demand:
            answer = {"decision": "block", "reason": f"Execution contract {state['url']} remains continue. <&>"}
        else:
            state["handoff"] = "Incomplete."
    path.write_text(json.dumps(state))
    return answer
'''
REVIEW = '''
def validate(value):
    return value

validate_transition = validate
'''
URL = "https://github.com/example/private/issues/7#issuecomment-8"
FOREIGN = {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
    {"type": "input_text", "text": '<hook_prompt hook_run_id="stop:1:other">Another hook asks for more.</hook_prompt>'}]}}


class FakeCodex:
    """Replace only the Codex process: same arguments, hook events, rollout and output files."""

    def __init__(self, test):
        self.test, self.hosts, self.prompts = test, {}, []
        self.deliver = self.record_demands = self.delete = True

    def __call__(self, argv, prompt, cwd, timeout, events):
        events.touch()
        if "delete" in argv:
            if self.delete:
                self.hosts[argv[-1]].rollout.unlink()
            return 0
        self.prompts.append(prompt)
        turn = next(turn for turns in verify.SCENARIOS.values() for turn in turns
                    if turn.prompt.format(url=URL) == prompt)
        if "resume" in argv:
            host = self.hosts[argv[argv.index("resume") + 1]]
        else:
            folder = self.test.codex_home / "sessions/2026/01/02"
            folder.mkdir(parents=True, exist_ok=True)
            hook, review = (verify.load(self.test.repo / "hooks" / name) for name in ("execution_stop.py", "stop_review.py"))
            host = verify.Rehearsal(hook, review, cwd, self.test.state_dir, folder / "new", "contract")
            host.rollout = host.rollout.rename(folder / f"rollout-2026-01-02T03-04-05-{host.session}.jsonl")
            self.hosts[host.session] = host
        if self.deliver:
            host.send(turn, prompt)
        if not self.record_demands:
            host.rollout.write_text("")
        with host.rollout.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(FOREIGN) + "\n")
        events.write_text(json.dumps({"type": "thread.started", "thread_id": host.session}) + "\n")
        return 0


class ExecutionStopDetectorTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.repo, self.codex_home, self.state_dir = root / "environment", root / "codex", root / "state"
        for folder in (self.repo / "hooks", self.codex_home, self.state_dir, root / "evidence"):
            folder.mkdir(parents=True)
        self.hook = self.repo / "hooks/execution_stop.py"
        self.hook.write_text(HOOK, encoding="utf-8")
        (self.repo / "hooks/stop_review.py").write_text(REVIEW, encoding="utf-8")
        self.published = self.repo / "hooks/published.txt"
        self.published.write_text(verify.CONTRACT.read_text(encoding="utf-8"), encoding="utf-8", newline="\r\n")
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "-q", "--allow-empty", "-m", "fixture"], check=True)
        self.register(self.hook)
        self.foreign_cache = self.state_dir / "another-session.json"
        self.foreign_cache.write_text("{}")
        self.args = argparse.Namespace(
            environment_repo=self.repo, evidence_root=root / "evidence", agent="detector fixture", scenario=None,
            doctor_only=False, live=False, contract_url=URL, codex=sys.executable, codex_home=self.codex_home, timeout=5)

    def register(self, script):
        line = f'"{sys.executable}" -I -B "{script}" --state-dir "{self.state_dir}" --codex codex --timeout 24'
        document = {"hooks": {name: [{"hooks": [{"type": "command", "command": "other-hook"}]},
                                     {"hooks": [{"type": "command", "command": line}]}]
                              for name in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "Interrupt")}}
        (self.codex_home / "hooks.json").write_text(json.dumps(document), encoding="utf-8")

    def attempt(self, codex=None):
        with patch.object(verify, "launch", codex or self.fail), contextlib.redirect_stdout(io.StringIO()) as output:
            code = verify.run(self.args)
        path = Path(output.getvalue().strip())
        result = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(all((path.parent / name).is_file() for name in result["cleanup"]["retained_artifacts"]))
        if "owned_resources" in result:
            self.assertFalse(Path(result["owned_resources"]["scratch"]).exists())
        return code, result

    def failures(self, result, mode="rehearsal"):
        return {name: row["error"] for name, row in result["scenarios"][mode].items() if row["result"] != "pass"}

    def test_working_hook_rehearses_every_scenario_without_codex(self):
        code, result = self.attempt()
        self.assertEqual((code, result["result"], self.failures(result)), (0, "pass", {}))
        self.assertEqual(set(result["scenarios"]["rehearsal"]), set(verify.SCENARIOS))
        self.assertIn("live-codex-session", result["not_run"])

    def test_each_broken_behavior_fails_its_scenario(self):
        cases = {
            "never-demands": {"initial-ready", "no-progress", "authorized-resume"},
            "demands-without-progress": {"no-progress"},
            "demands-while-blocked": {"no-progress", "blocked", "authorized-resume", "cancel-suspend"},
            "resume-ignored": {"authorized-resume"},
            "resume-rebinds": {"authorized-resume"},
            "resume-drops-issue": {"authorized-resume"},
            "suspend-ignored": {"cancel-suspend"},
            "cancel-keeps-request": {"cancel-suspend"},
            "unusable-binding": set(verify.SCENARIOS),
        }
        for fault, scenarios in cases.items():
            with self.subTest(fault=fault):
                self.hook.write_text(HOOK.replace('FAULT = "none"', f'FAULT = "{fault}"'), encoding="utf-8")
                code, result = self.attempt()
                self.assertEqual((code, result["feature_result"]), (1, "fail"))
                self.assertEqual(set(self.failures(result)), scenarios)

    def test_resume_prompt_that_forbids_tools_fails_before_any_live_session(self):
        blocked, resume = verify.SCENARIOS["authorized-resume"]
        wrong = dataclasses.replace(resume, prompt=resume.prompt + " Use no tools in this reply.")
        self.args.live = True
        with patch.dict(verify.SCENARIOS, {"authorized-resume": (blocked, wrong)}):
            code, result = self.attempt()
        self.assertEqual(code, 1)
        self.assertEqual(set(self.failures(result)), {"authorized-resume"})
        self.assertNotIn("live", result["scenarios"])
        self.assertIn("no Codex session was started", result["error"])

    def test_live_run_passes_and_removes_only_its_own_state(self):
        self.args.live = True
        codex = FakeCodex(self)
        code, result = self.attempt(codex)
        self.assertEqual((code, self.failures(result, "live"), result["cleanup"]["problems"]), (0, {}, []))
        self.assertEqual(len(codex.prompts), sum(len(turns) for turns in verify.SCENARIOS.values()))
        self.assertEqual(list(self.state_dir.iterdir()), [self.foreign_cache])
        self.assertEqual(list(self.codex_home.rglob("rollout-*")), [])
        self.assertNotIn("live-codex-session", result["not_run"])

    def test_live_run_needs_the_hook_and_the_native_continuation(self):
        self.args.live, self.args.scenario = True, ["initial-ready"]
        for setting, message in (("deliver", "left no cache"), ("record_demands", "continuations is 1, observed 0")):
            with self.subTest(setting=setting):
                codex = FakeCodex(self)
                setattr(codex, setting, False)
                code, result = self.attempt(codex)
                self.assertEqual(code, 1)
                self.assertIn(message, self.failures(result, "live")["initial-ready"])
                self.assertEqual(result["scenarios"]["rehearsal"]["initial-ready"]["result"], "pass")
                self.assertEqual(list(self.state_dir.iterdir()), [self.foreign_cache])
                self.assertIn("blocked", result["not_run"])

    def test_codex_timeout_fails_and_still_cleans_up(self):
        self.args.live, self.args.scenario = True, ["initial-ready"]
        codex = FakeCodex(self)

        def outlive(argv, *rest):
            code = codex(argv, *rest)
            return code if "delete" in argv else None

        code, result = self.attempt(outlive)
        self.assertEqual((code, result["cleanup"]["problems"]), (1, []))
        self.assertIn("did not finish", self.failures(result, "live")["initial-ready"])
        self.assertIn("live-initial-ready-final.json", result["cleanup"]["retained_artifacts"])
        self.assertEqual(list(self.state_dir.iterdir()), [self.foreign_cache])

    def test_remaining_session_cannot_pass(self):
        self.args.live, self.args.scenario = True, ["blocked"]
        codex = FakeCodex(self)
        codex.delete = False
        code, result = self.attempt(codex)
        self.assertEqual((code, result["feature_result"], result["result"]), (1, "pass", "fail"))
        self.assertIn("the Codex session remains", result["cleanup"]["problems"][0])

    def test_unusable_binding_never_deletes_another_session(self):
        self.args.live, self.args.scenario = True, ["blocked"]
        codex = FakeCodex(self)

        def corrupt(argv, *rest):
            code = codex(argv, *rest)
            for path in self.state_dir.glob("*.json"):
                state = json.loads(path.read_text())
                if "binding" in state:
                    path.write_text(json.dumps({**state, "binding": ""}))
            return code

        code, result = self.attempt(corrupt)
        self.assertEqual(code, 1)
        self.assertIn("unusable binding", result["cleanup"]["problems"][0])
        self.assertTrue(self.foreign_cache.is_file())

    def test_missing_live_prerequisites_block_before_any_session(self):
        self.args.live = True
        other = self.repo.parent / "other/execution_stop.py"

        def wrong_contract():
            self.published.write_text("A real task.", encoding="utf-8")

        def wrong_checkout():
            self.register(other)

        def no_url():
            self.args.contract_url = None

        for break_it, message in ((no_url, "--contract-url"), (wrong_contract, "does not hold the text"),
                                  (wrong_checkout, "not the selected checkout")):
            with self.subTest(case=break_it.__name__):
                self.args.contract_url = URL
                break_it()
                code, result = self.attempt()
                self.assertEqual((code, result["result"], result["scenarios"]), (2, "blocked", {}))
                self.assertIn(message, result["error"])

    def test_doctor_only_is_not_run(self):
        self.args.live = self.args.doctor_only = True
        code, result = self.attempt()
        self.assertEqual((code, result["result"], result["scenarios"]), (3, "not-run", {}))

    def test_deadline_ends_the_process_and_keeps_its_events(self):
        events = self.repo.parent / "slow.events.jsonl"
        script = "import sys, time; print('{}', flush=True); time.sleep(60)"
        self.assertIsNone(verify.launch([sys.executable, "-c", script], "", self.repo, 3, events))
        self.assertEqual(events.read_text().strip(), "{}")


if __name__ == "__main__":
    unittest.main()
