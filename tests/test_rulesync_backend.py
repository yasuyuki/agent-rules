import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location("rulesync_backend", ROOT / "bin" / "rulesync_backend.py")
backend = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backend)
RULESYNC = Path(os.environ.get("RULESYNC_EXECUTABLE", ROOT / "node_modules" / ".bin" / ("rulesync.cmd" if os.name == "nt" else "rulesync")))
if not RULESYNC.is_file():
    raise RuntimeError("Rulesync 54.0.0 is required; run npm ci or set RULESYNC_EXECUTABLE")


class RulesyncBackendTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "project with spaces"
        self.root.mkdir()
        self.src = self.root / "src"
        (self.src / "rules").mkdir(parents=True)
        (self.src / "skills" / "demo").mkdir(parents=True)
        self.rule("a", "Hello")
        self.skill("demo", "Demo")
        self.config = self.root / "config.json"
        self.write_config()

    def tearDown(self):
        self.temp.cleanup()

    def write_config(self, roots=None):
        self.config.write_text(json.dumps({"version": 1, "input_roots": roots or ["src"], "targets": ["codexcli", "claudecode", "grokcli"], "output_root": "out", "global": False, "features": ["rules", "skills"]}))

    def rule(self, name, text):
        (self.src / "rules" / f"{name}.md").write_text(f"---\ndescription: {name}\n---\n# {text}\n")

    def skill(self, name, text):
        directory = self.src / "skills" / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {text}\n---\n# {text}\n")
        (directory / "reference.md").write_text(f"support for {text}\n")
        executable = directory / "tool.sh"
        executable.write_text("#!/bin/sh\nexit 0\n")
        executable.chmod(0o755)

    def apply(self):
        return backend.apply(self.config, str(RULESYNC))

    def frontmatter(self, path):
        script = """const {createRequire} = require('node:module');
const {readFileSync, realpathSync} = require('node:fs');
const {load} = createRequire(realpathSync(process.argv[1]))('js-yaml-v4');
process.stdout.write(JSON.stringify(load(readFileSync(process.argv[2], 'utf8').split(/^---$/m)[1])));"""
        result = subprocess.run([shutil.which("node") or "node", "-e", script,
                                 str(RULESYNC), str(path)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_standard_license_survives_generation_and_reapply(self):
        skill = self.src / "skills/demo"
        source = skill / "SKILL.md"
        source.write_text("---\nname: demo\ndescription: Demo\nlicense: MIT\n---\n# Demo\n",
                          encoding="utf-8")
        (skill / "LICENSE").write_bytes(b"Synthetic MIT license\n")
        before = {path: (path.read_bytes(), path.stat().st_mode)
                  for path in self.src.rglob("*") if path.is_file()}
        plan = self.preview_matches_apply()
        self.assertTrue(plan["changes"])
        for directory in (".agents", ".grok", ".claude"):
            placed = self.root / "out" / directory / "skills/demo"
            self.assertEqual(self.frontmatter(placed / "SKILL.md"),
                             {"name": "demo", "description": "Demo", "license": "MIT"})
            self.assertTrue((placed / "SKILL.md").read_text().endswith("# Demo\n"))
            for name in ("LICENSE", "reference.md", "tool.sh"):
                self.assertEqual((placed / name).read_bytes(), (skill / name).read_bytes())
                self.assertEqual((placed / name).stat().st_mode, (skill / name).stat().st_mode)
        self.assertEqual(before, {path: (path.read_bytes(), path.stat().st_mode)
                                  for path in self.src.rglob("*") if path.is_file()})
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        self.assertEqual(self.preview_matches_apply(), {"changes": [], "manifest": False})
        self.assertFalse(self.apply())

    def test_quoted_license_values_keep_yaml_meaning(self):
        cases = (("quoted", '"true"', "true"),
                 ("proprietary", '"Proprietary: see LICENSE # terms"', "Proprietary: see LICENSE # terms"),
                 ("multiline", '"MIT\\n---\\nname: injected"', "MIT\n---\nname: injected"))
        for name, value, expected in cases:
            self.skill(name, "Quoted license")
            (self.src / "skills" / name / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: Quoted license\nlicense: {value}\n---\n# License\n",
                encoding="utf-8")
        before = {path: path.read_bytes() for path in self.src.rglob("*") if path.is_file()}
        self.assertTrue(self.apply())
        for name, value, expected in cases:
            for target in (".agents", ".grok", ".claude"):
                path = self.root / "out" / target / "skills" / name / "SKILL.md"
                self.assertEqual(self.frontmatter(path),
                                 {"name": name, "description": "Quoted license", "license": expected})
                self.assertTrue(path.read_text().endswith("# License\n"))
        self.assertEqual(before, {path: path.read_bytes() for path in self.src.rglob("*") if path.is_file()})

    def test_other_standard_field_loss_is_refused_before_output_writes(self):
        self.set_targets(["codexcli"])
        source = self.src / "skills/demo/SKILL.md"
        fields = (("compatibility", "Requires Python 3.12"),
                  ("allowed-tools", "Read"))
        for field, value in fields:
            source.write_text(f"---\nname: demo\ndescription: Demo\n{field}: {value}\n---\n# Demo\n",
                              encoding="utf-8")
            before = source.read_bytes()
            for operation in (backend.preview, backend.apply, backend.check):
                with self.subTest(field=field, operation=operation.__name__):
                    with self.assertRaisesRegex(backend.BackendError,
                                                f"codexcli.*{field}|{field}.*codexcli"):
                        operation(self.config, str(RULESYNC))
                    self.assertFalse((self.root / "out").exists())
                    self.assertEqual(source.read_bytes(), before)

    def test_cursor_and_antigravity_keep_license(self):
        source = self.src / "skills/demo/SKILL.md"
        source.write_text("---\nname: demo\ndescription: Demo\nlicense: MIT\n---\n# Demo\n",
                          encoding="utf-8")
        for global_mode, placed in ((False, (".cursor/skills", ".agents/skills")),
                                    (True, (".cursor/skills", ".gemini/config/skills"))):
            with self.subTest(global_mode=global_mode):
                shutil.rmtree(self.root / "out", ignore_errors=True)
                self.set_targets(["cursor", "antigravity-cli"], global_mode)
                self.config.write_text(self.config.read_text().replace('["rules", "skills"]', '["skills"]'))
                self.assertTrue(self.apply())
                for directory in placed:
                    path = self.root / "out" / directory / "demo/SKILL.md"
                    self.assertEqual(self.frontmatter(path),
                                     {"name": "demo", "description": "Demo", "license": "MIT"})
                    self.assertTrue(path.read_text().endswith("# Demo\n"))
                self.assertTrue(backend.check(self.config, str(RULESYNC)))

    def test_nonstandard_field_types_are_refused_before_output_writes(self):
        self.set_targets(["claudecode"])
        source = self.src / "skills/demo/SKILL.md"
        for field, value in (("metadata", "{version: 1}"),
                             ("compatibility", "{tools: [python]}"),
                             ("allowed-tools", "[Read]"),
                             ("license", "true")):
            source.write_text(f"---\nname: demo\ndescription: Demo\n{field}: {value}\n---\n# Demo\n",
                              encoding="utf-8")
            with self.subTest(field=field):
                with self.assertRaisesRegex(backend.BackendError,
                                            f"claudecode.*{field}|{field}.*claudecode"):
                    self.apply()
                self.assertFalse((self.root / "out").exists())

    def test_target_overrides_and_skill_selection_keep_meaning(self):
        source = self.src / "skills/demo/SKILL.md"
        source.write_text("---\nname: demo\ndescription: Demo\nlicense: MIT\n"
                          "codexcli:\n  short-description: Compact demo\n"
                          "claudecode:\n  license: Apache-2.0\n---\n# Demo\n", encoding="utf-8")
        self.skill("only-claude", "Claude only")
        selected = self.src / "skills/only-claude/SKILL.md"
        selected.write_text("---\nname: only-claude\ndescription: Claude only\n"
                            "license: MIT\ntargets: [claudecode]\n---\n# Selected\n", encoding="utf-8")
        self.assertTrue(self.apply())
        out = self.root / "out"
        self.assertEqual(self.frontmatter(out / ".agents/skills/demo/SKILL.md"),
                         {"name": "demo", "description": "Demo", "license": "MIT",
                          "metadata": {"short-description": "Compact demo"}})
        self.assertEqual(self.frontmatter(out / ".claude/skills/demo/SKILL.md")["license"], "Apache-2.0")
        self.assertEqual(self.frontmatter(out / ".grok/skills/demo/SKILL.md")["license"], "MIT")
        self.assertTrue((out / ".claude/skills/only-claude/SKILL.md").is_file())
        self.assertFalse((out / ".agents/skills/only-claude").exists())
        self.assertFalse((out / ".grok/skills/only-claude").exists())

    def test_metadata_and_target_overrides_survive_generation(self):
        source = self.src / "skills/demo/SKILL.md"
        source.write_text("---\nname: demo\ndescription: Demo\nlicense: MIT\nmetadata:\n  owner: root\n"
                          "grokcli:\n  license: Apache-2.0\n"
                          "antigravity-cli:\n  metadata:\n    owner: agy\n---\n# Demo\n", encoding="utf-8")
        self.set_targets(["codexcli", "grokcli", "antigravity-cli"], True)
        self.assertTrue(self.apply())
        out = self.root / "out"
        self.assertEqual(self.frontmatter(out / ".agents/skills/demo/SKILL.md"),
                         {"name": "demo", "description": "Demo", "license": "MIT", "metadata": {"owner": "root"}})
        self.assertEqual(self.frontmatter(out / ".grok/skills/demo/SKILL.md"),
                         {"name": "demo", "description": "Demo", "license": "Apache-2.0", "metadata": {"owner": "root"}})
        self.assertEqual(self.frontmatter(out / ".gemini/config/skills/demo/SKILL.md"),
                         {"name": "demo", "description": "Demo", "license": "MIT", "metadata": {"owner": "agy"}})

    def test_disabled_model_invocation_reaches_codex_and_antigravity(self):
        source = self.src / "skills/demo/SKILL.md"
        source.write_text("---\nname: demo\ndescription: Demo\ndisable-model-invocation: true\n---\n# Demo\n",
                          encoding="utf-8")
        self.set_targets(["codexcli", "antigravity-cli"], True)
        self.assertTrue(self.apply())
        out = self.root / "out"
        for directory in (".agents/skills", ".gemini/config/skills"):
            self.assertIs(self.frontmatter(out / directory / "demo/SKILL.md")["disable-model-invocation"], True)
        policy = out / ".agents/skills/demo/agents/openai.yaml"
        self.assertEqual(policy.read_text(), "policy:\n  allow_implicit_invocation: false\n")
        self.assertIn(".agents/skills/demo/agents/openai.yaml", (out / backend.MANIFEST).read_text())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))

    def test_generated_license_conflict_is_refused_before_output_writes(self):
        self.set_targets(["codexcli"])
        source = self.src / "skills/demo/SKILL.md"
        source.write_text("---\nname: demo\ndescription: Demo\nlicense: MIT\n---\n# Demo\n",
                          encoding="utf-8")
        run = subprocess.run

        def conflicting_generation(command, **kwargs):
            result = run(command, **kwargs)
            if "generate" in command and result.returncode == 0:
                stage = Path(command[command.index("--output-roots") + 1])
                generated = stage / ".agents/skills/demo/SKILL.md"
                generated.write_text("---\nname: demo\ndescription: Demo\nlicense: BSD-3-Clause\n---\n# Demo\n",
                                     encoding="utf-8")
            return result

        with patch.object(backend.subprocess, "run", side_effect=conflicting_generation):
            with self.assertRaisesRegex(backend.BackendError, "codexcli.*license|license.*codexcli"):
                self.apply()
        self.assertFalse((self.root / "out").exists())

    def test_actual_generation_update_delete_noop_and_check(self):
        self.assertTrue(self.apply())
        out = self.root / "out"
        self.assertTrue((out / "AGENTS.md").is_file())
        self.assertTrue((out / ".claude/rules/a.md").is_file())
        self.assertTrue((out / ".grok/skills/demo/SKILL.md").is_file())
        self.assertTrue((out / ".agents/skills/demo/reference.md").is_file())
        self.assertEqual((out / ".agents/skills/demo/tool.sh").stat().st_mode & 0o777,
                         (self.src / "skills/demo/tool.sh").stat().st_mode & 0o777)
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        old_mtime = (out / "AGENTS.md").stat().st_mtime_ns
        self.assertFalse(self.apply())
        self.assertEqual(old_mtime, (out / "AGENTS.md").stat().st_mtime_ns)
        self.rule("a", "Updated")
        self.assertTrue(self.apply())
        self.assertIn("Updated", (out / "AGENTS.md").read_text())
        (self.src / "rules/a.md").unlink()
        self.assertTrue(self.apply())
        self.assertFalse((out / "AGENTS.md").exists())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))

    def snapshot(self):
        out = self.root / "out"
        if not out.exists():
            return {}
        return {path.relative_to(out).as_posix(): (None if path.is_dir() else path.read_bytes(),
                                                   path.stat().st_mode, path.stat().st_mtime_ns)
                for path in out.rglob("*")}

    def preview_matches_apply(self, repeat=False):
        before = self.snapshot()
        sources = {path: path.read_bytes() for path in self.src.rglob("*") if path.is_file()}
        plan = backend.preview(self.config, str(RULESYNC))
        if repeat:
            self.assertEqual(plan, backend.preview(self.config, str(RULESYNC)))
        self.assertEqual(before, self.snapshot())
        self.assertEqual(sources, {path: path.read_bytes() for path in self.src.rglob("*") if path.is_file()})
        self.assertEqual(plan["changes"], sorted(plan["changes"], key=lambda change: change["path"]))
        self.apply()
        after = self.snapshot()
        metadata = {backend.MANIFEST, backend.LOCK}
        files = lambda tree: {rel: value[:2] for rel, value in tree.items()
                              if rel not in metadata and not stat.S_ISDIR(value[1])}
        old, new = files(before), files(after)
        actual = sorted([{"path": rel, "operation": "add"} for rel in new.keys() - old.keys()]
                        + [{"path": rel, "operation": "delete"} for rel in old.keys() - new.keys()]
                        + [{"path": rel, "operation": "update"} for rel in old.keys() & new.keys() if old[rel] != new[rel]],
                        key=lambda change: change["path"])
        self.assertEqual(plan["changes"], actual)
        self.assertEqual(plan["manifest"], before.get(backend.MANIFEST, (None,))[0] != after[backend.MANIFEST][0])
        return plan

    def test_preview_lists_exact_apply_changes_without_writing(self):
        plan = self.preview_matches_apply()
        operations = {change["operation"] for change in plan["changes"]}
        paths = {change["path"] for change in plan["changes"]}
        self.assertEqual(operations, {"add"})
        self.assertTrue({"AGENTS.md", ".claude/rules/a.md", ".grok/skills/demo/SKILL.md",
                         ".agents/skills/demo/tool.sh", ".claude/skills/demo/reference.md"} <= paths)
        self.assertTrue(plan["manifest"])
        self.assertEqual(self.preview_matches_apply(), {"changes": [], "manifest": False})
        self.rule("a", "Updated")
        self.skill("demo", "Changed")
        self.skill("extra", "Extra")
        if os.name != "nt":
            (self.src / "skills/demo/tool.sh").chmod(0o700)
        plan = self.preview_matches_apply(repeat=True)
        by_operation = {}
        for change in plan["changes"]:
            by_operation.setdefault(change["operation"], set()).add(change["path"])
        self.assertEqual(set(by_operation), {"add", "update"})
        self.assertIn(".claude/skills/extra/SKILL.md", by_operation["add"])
        self.assertTrue({"AGENTS.md", ".claude/rules/a.md", ".agents/skills/demo/SKILL.md",
                         ".grok/skills/demo/reference.md"} <= by_operation["update"])
        self.assertEqual(".agents/skills/demo/tool.sh" in by_operation["update"], os.name != "nt")
        shutil.rmtree(self.src / "skills/extra")
        plan = self.preview_matches_apply()
        self.assertEqual({change["operation"] for change in plan["changes"]}, {"delete"})
        self.assertIn(".agents/skills/extra/reference.md", {change["path"] for change in plan["changes"]})
        self.assertEqual(self.preview_matches_apply(), {"changes": [], "manifest": False})

    @unittest.skipIf(os.name == "nt", "POSIX umask and group write bits")
    def test_umask_write_bits_do_not_change_desired_output(self):
        (self.src / "rules/agy.md").write_text('---\nroot: false\ntargets: ["antigravity-cli"]\n---\n# Agy\n')
        group = self.root / "src-group"
        shutil.copytree(self.src, group)
        for tree, plain, executable in ((self.src, 0o644, 0o755), (group, 0o664, 0o775)):
            for path in tree.rglob("*"):
                if path.is_file():
                    path.chmod(executable if path.name == "tool.sh" else plain)
        configs = {}
        for name, source in (("plain", "src"), ("group", "src-group")):
            for scope, targets, features in (("project", ["codexcli", "claudecode", "antigravity-cli"], ["skills"]),
                                             ("global", ["codexcli", "claudecode", "antigravity-cli"], ["rules", "skills"])):
                configs[name, scope] = self.root / f"{name}-{scope}.json"
                configs[name, scope].write_text(json.dumps({"version": 1, "input_roots": [source], "targets": targets, "output_root": "out" if scope == "global" else "out-project",
                                                            "global": scope == "global", "features": features}))
        previous = os.umask(0o002)
        try:
            for scope in ("project", "global"):
                plain, grouped = configs["plain", scope], configs["group", scope]
                self.assertEqual(backend.preview(plain, str(RULESYNC)), backend.preview(grouped, str(RULESYNC)))
                self.assertTrue(backend.apply(grouped, str(RULESYNC)))
                out = self.root / ("out" if scope == "global" else "out-project")
                modes = {path.relative_to(out).as_posix(): path.stat().st_mode & 0o777 for path in out.rglob("*")
                         if path.is_file() and path.name not in (backend.MANIFEST, backend.LOCK)}
                self.assertEqual({mode for rel, mode in modes.items() if not rel.endswith("tool.sh")}, {0o644})
                self.assertEqual({mode for rel, mode in modes.items() if rel.endswith("tool.sh")}, {0o755})
                for config in (plain, grouped):
                    self.assertTrue(backend.check(config, str(RULESYNC)))
                    self.assertEqual(backend.preview(config, str(RULESYNC)), {"changes": [], "manifest": False})
                    self.assertFalse(backend.apply(config, str(RULESYNC)))
            self.assertIn(".gemini/config/rules/agy.md", modes)
            self.assertIn(".agents/skills/demo/tool.sh", modes)

            self.src, self.config = group, configs["group", "global"]
            (group / "skills/demo/tool.sh").chmod(0o664)
            (group / "rules/agy.md").chmod(0o600)
            self.assertFalse(backend.check(self.config, str(RULESYNC)))
            plan = self.preview_matches_apply()
            self.assertEqual({change["path"] for change in plan["changes"]},
                             {".gemini/config/rules/agy.md", *(rel for rel in modes if rel.endswith("tool.sh"))})
            self.assertEqual((out / ".gemini/config/rules/agy.md").stat().st_mode & 0o777, 0o600)
            self.assertEqual((out / ".agents/skills/demo/tool.sh").stat().st_mode & 0o777, 0o644)
            self.assertFalse(backend.check(configs["plain", "global"], str(RULESYNC)))

            # An adapter that carried the umask recorded and wrote group write; that
            # one-time mode change is reported and applied, not hidden.
            manifest = json.loads((out / backend.MANIFEST).read_text())
            for entry in manifest["files"]:
                if entry["path"] == ".claude/rules/a.md":
                    entry["mode"] = 0o664
            (out / backend.MANIFEST).write_text(json.dumps(manifest))
            (out / ".claude/rules/a.md").chmod(0o664)
            self.assertFalse(backend.check(self.config, str(RULESYNC)))
            self.assertEqual(self.preview_matches_apply(), {"changes": [{"path": ".claude/rules/a.md", "operation": "update"}], "manifest": True})
            self.assertEqual((out / ".claude/rules/a.md").stat().st_mode & 0o777, 0o644)
            self.assertTrue(backend.check(self.config, str(RULESYNC)))
        finally:
            os.umask(previous)

    def test_preview_fails_closed_on_conflicts_without_writing(self):
        out = self.root / "out"
        self.assertFalse(out.exists())
        backend.preview(self.config, str(RULESYNC))
        self.assertFalse(out.exists())
        self.apply()
        self.rule("a", "Pending")
        owned = out / "AGENTS.md"
        original = owned.read_bytes()
        conflicts = (
            ("externally modified", lambda: owned.write_bytes(b"edited"), lambda: owned.write_bytes(original)),
            ("unowned file", lambda: (self.rule("b", "B"), (out / ".claude/rules/b.md").write_text("mine")),
             lambda: ((self.src / "rules/b.md").unlink(), (out / ".claude/rules/b.md").unlink())),
            ("same-name skill", lambda: (self.skill("other", "Other"), (out / ".agents/skills/other").mkdir()),
             lambda: (shutil.rmtree(self.src / "skills/other"), (out / ".agents/skills/other").rmdir())),
            ("pending Rulesync transaction", lambda: (out / backend.JOURNAL).write_text("{}"),
             lambda: (out / backend.JOURNAL).unlink()),
        )
        for reason, create, remove in conflicts:
            with self.subTest(reason=reason):
                create()
                before = self.snapshot()
                with self.assertRaisesRegex(backend.BackendError, reason):
                    backend.preview(self.config, str(RULESYNC))
                self.assertEqual(before, self.snapshot())
                remove()
        if os.name != "nt":
            os.chmod(owned, 0o600)
            with self.assertRaisesRegex(backend.BackendError, "externally modified"):
                backend.preview(self.config, str(RULESYNC))

    def set_targets(self, targets, global_mode=False):
        data = json.loads(self.config.read_text())
        data["targets"], data["global"] = targets, global_mode
        self.config.write_text(json.dumps(data))

    def test_removed_target_outputs_are_retired_and_readded(self):
        out = self.root / "out"
        self.assertTrue(self.apply())
        (out / ".claude/settings.json").write_text("{}")
        (out / ".claude/skills/mine").mkdir()
        (out / ".claude/skills/mine/SKILL.md").write_text("mine")
        agents = (out / "AGENTS.md").read_bytes()
        shared = {path: path.read_bytes() for path in (out / ".agents").rglob("*") if path.is_file()}
        for targets, gone in ((["codexcli", "claudecode"], ".grok/"), (["codexcli"], ".claude/")):
            with self.subTest(targets=targets):
                retired = {rel for rel in json.loads((out / backend.MANIFEST).read_text())["files"]
                           for rel in [rel["path"]] if rel.startswith(gone)}
                self.assertTrue(retired)
                self.set_targets(targets)
                self.assertFalse(backend.check(self.config, str(RULESYNC)))
                plan = self.preview_matches_apply()
                self.assertEqual(plan, {"changes": [{"path": rel, "operation": "delete"} for rel in sorted(retired)],
                                        "manifest": True})
                self.assertTrue(backend.check(self.config, str(RULESYNC)))
                self.assertFalse(self.apply())
                self.assertEqual(agents, (out / "AGENTS.md").read_bytes())
                self.assertEqual(shared, {path: path.read_bytes() for path in (out / ".agents").rglob("*") if path.is_file()})
        self.assertEqual((out / ".claude/settings.json").read_text(), "{}")
        self.assertEqual((out / ".claude/skills/mine/SKILL.md").read_text(), "mine")
        self.assertFalse((out / ".claude/rules/a.md").exists())
        self.set_targets(["codexcli", "claudecode"])
        self.assertTrue(self.apply())
        self.assertTrue((out / ".claude/rules/a.md").is_file())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        self.assertFalse(self.apply())

    def test_removed_target_retirement_refuses_unsafe_state_without_writing(self):
        out = self.root / "out"
        self.set_targets(["codexcli", "claudecode"])
        self.assertTrue(self.apply())
        self.set_targets(["codexcli"])
        owned = out / ".claude/rules/a.md"
        original = owned.read_bytes()
        manifest = (out / backend.MANIFEST).read_text()
        foreign = json.loads(manifest)
        foreign["files"].append({"path": "README.md", "sha256": "0" * 64, "mode": 0o644})
        linked = self.root / "linked-rules"

        def link_rules():
            shutil.copytree(out / ".claude/rules", linked)
            shutil.rmtree(out / ".claude/rules")
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(out / ".claude/rules"), str(linked)],
                               check=True, capture_output=True)
            else:
                (out / ".claude/rules").symlink_to(linked, target_is_directory=True)

        def unlink_rules():
            os.rmdir(out / ".claude/rules") if os.name == "nt" else (out / ".claude/rules").unlink()
            shutil.copytree(linked, out / ".claude/rules")
            shutil.rmtree(linked)

        journal = json.dumps({"version": 1, "directories": [], "files": [
            {"path": ".claude/rules/a.md", "before": {"data": "YQ==", "mode": 0o644}, "after": None}]})
        conflicts = (
            ("externally modified", lambda: owned.write_bytes(b"edited"), lambda: owned.write_bytes(original)),
            ("invalid ownership manifest", lambda: (out / backend.MANIFEST).write_text(json.dumps(foreign)),
             lambda: (out / backend.MANIFEST).write_text(manifest)),
            ("symlink or junction", link_rules, unlink_rules),
            ("pending", lambda: (out / backend.JOURNAL).write_text(journal),
             lambda: (out / backend.JOURNAL).unlink()),
        )
        for reason, create, remove in conflicts:
            with self.subTest(reason=reason):
                create()
                before = self.snapshot()
                for operation in (backend.check, backend.preview, backend.apply):
                    with self.assertRaisesRegex(backend.BackendError, reason):
                        operation(self.config, str(RULESYNC))
                    self.assertEqual(before, self.snapshot())
                remove()
        mode = owned.stat().st_mode & 0o777
        owned.unlink()
        (out / backend.JOURNAL).write_bytes(backend._journal_bytes({owned: (original, mode)}, {owned: None}, out, []))
        self.assertTrue(self.apply())
        self.assertFalse((out / backend.JOURNAL).exists())
        self.assertFalse(owned.exists())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))

    def test_removed_global_target_is_retired(self):
        out = self.root / "out"
        self.set_targets(["codexcli", "claudecode"], global_mode=True)
        self.assertTrue(self.apply())
        self.assertTrue(any((out / ".claude").rglob("*.md")))
        self.set_targets(["codexcli"], global_mode=True)
        plan = self.preview_matches_apply()
        self.assertEqual({change["operation"] for change in plan["changes"]}, {"delete"})
        self.assertFalse(any((out / ".claude").rglob("*.md")))
        self.assertTrue((out / ".codex/AGENTS.md").is_file())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))

    def test_cursor_project_ownership_update_delete_and_global_skills(self):
        data = json.loads(self.config.read_text())
        data['targets'] = ['codexcli', 'cursor']
        self.config.write_text(json.dumps(data))
        rule = self.src / 'rules/a.md'
        rule.write_text('---\ndescription: Example\ncursor: {alwaysApply: true}\n---\n# Hello\n')
        out = self.root / 'out'
        native = out / '.cursor/rules/a.mdc'
        native.parent.mkdir(parents=True)
        native.write_text('handwritten')
        with self.assertRaisesRegex(backend.BackendError, 'unowned file'):
            self.apply()
        self.assertEqual(native.read_text(), 'handwritten')
        native.unlink()
        self.assertTrue(self.apply())
        self.assertIn('alwaysApply: true', native.read_text())
        self.assertTrue((out / 'AGENTS.md').is_file())
        self.assertTrue((out / '.cursor/skills/demo/reference.md').is_file())
        before = native.stat().st_mtime_ns
        self.assertFalse(self.apply())
        self.assertEqual(before, native.stat().st_mtime_ns)
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        original = native.read_bytes()
        native.write_text('external edit')
        with self.assertRaisesRegex(backend.BackendError, 'externally modified'):
            self.apply()
        native.write_bytes(original)
        rule.write_text('---\ndescription: Updated\ncursor: {alwaysApply: true}\n---\n# Updated\n')
        self.assertTrue(self.apply())
        self.assertIn('Updated', native.read_text())
        rule.unlink()
        self.assertTrue(self.apply())
        self.assertFalse(native.exists())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        data['targets'] = ['cursor']
        data['global'] = True
        data['output_root'] = 'global-out'
        data['features'] = ['skills']
        self.config.write_text(json.dumps(data))
        self.assertTrue(self.apply())
        self.assertTrue((self.root / 'global-out/.cursor/skills/demo/SKILL.md').is_file())
        self.assertFalse((self.root / 'global-out/.cursor/rules').exists())

    def test_antigravity_project_shares_codex_output_and_global_uses_config_rules(self):
        data = json.loads(self.config.read_text())
        data['targets'] = ['codexcli', 'antigravity-cli']
        self.config.write_text(json.dumps(data))
        (self.src / 'rules/a.md').write_text('---\nroot: false\ntargets: ["codexcli"]\n---\n# Hello\n')
        self.assertTrue(self.apply())
        out = self.root / 'out'
        self.assertIn('Hello', (out / 'AGENTS.md').read_text())
        self.assertTrue((out / '.agents/skills/demo/SKILL.md').is_file())
        self.assertFalse((out / '.gemini').exists())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        (self.src / 'rules/a.md').write_text('---\nroot: true\ntargets: ["antigravity-cli"]\n---\n# Global\n')
        (self.src / 'rules/b.md').write_text('---\nroot: true\ntargets: ["codexcli"]\n---\n# Codex only\n')
        (self.src / 'rules/c.md').write_text('---\nroot: true\ntargets:\n  - codexcli\n  - antigravity-cli\n---\n# Listed\n')
        data.update(targets=['antigravity-cli'], output_root='global-out', **{'global': True})
        self.config.write_text(json.dumps(data))
        home = self.root / 'global-out'
        # A manifest from the single-file, pre-1.3 layout owns GEMINI.md and the
        # old skill root; apply retires both.
        gemini = home / '.gemini/GEMINI.md'
        legacy = home / '.gemini/antigravity-cli/skills/demo/SKILL.md'
        legacy.parent.mkdir(parents=True)
        gemini.write_text('# Old\n')
        legacy.write_text('# Old skill\n')
        (home / backend.MANIFEST).write_text(json.dumps({'version': 1, 'files': [{
            'path': path.relative_to(home).as_posix(), 'sha256': backend._digest(path.read_bytes()),
            'mode': path.stat().st_mode & 0o777} for path in (gemini, legacy)]}))
        self.assertTrue(self.apply())
        self.assertFalse(gemini.exists())
        self.assertFalse(legacy.exists())
        self.assertEqual((home / '.gemini/config/rules/a.md').read_text(), '---\ntrigger: always_on\n---\n# Global\n')
        self.assertIn('# Listed', (home / '.gemini/config/rules/c.md').read_text())
        self.assertFalse((home / '.gemini/config/rules/b.md').exists())
        self.assertTrue((home / '.gemini/config/skills/demo/reference.md').is_file())
        self.assertFalse((home / '.gemini/antigravity-cli/skills/demo/reference.md').exists())
        self.assertFalse(self.apply())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))

    def test_rejects_unowned_file_and_same_name_skill(self):
        out = self.root / "out"
        (out / "AGENTS.md").parent.mkdir(parents=True)
        (out / "AGENTS.md").write_text("mine")
        with self.assertRaisesRegex(backend.BackendError, "unowned file"):
            self.apply()
        (out / "AGENTS.md").unlink()
        foreign = out / ".agents/skills/demo"
        foreign.mkdir(parents=True)
        (foreign / "note.txt").write_text("mine")
        with self.assertRaisesRegex(backend.BackendError, "same-name skill"):
            self.apply()

    def test_grok_refuses_existing_claude_policy(self):
        data = json.loads(self.config.read_text())
        data["targets"] = ["grokcli"]
        self.config.write_text(json.dumps(data))
        (self.src / "rules/a.md").write_text("---\ndescription: root\nroot: true\n---\n# Grok\n")
        output = self.root / "out"
        output.mkdir()
        policy = output / "CLAUDE.md"
        policy.write_text("user policy")
        with self.assertRaisesRegex(backend.BackendError, "existing CLAUDE.md"):
            self.apply()
        self.assertEqual(policy.read_text(), "user policy")

    def test_rejects_links_duplicate_sources_and_external_edit(self):
        linked = self.root / "linked"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(linked), str(self.src)],
                           check=True, capture_output=True)
        else:
            linked.symlink_to(self.src, target_is_directory=True)
        self.write_config(["linked"])
        with self.assertRaisesRegex(backend.BackendError, "symlink"):
            self.apply()
        self.write_config()
        self.assertTrue(self.apply())
        (self.root / "out/AGENTS.md").write_text("changed")
        with self.assertRaisesRegex(backend.BackendError, "externally modified"):
            self.apply()
        second = self.root / "second"
        shutil.copytree(self.src, second)
        self.write_config(["src", "second"])
        with self.assertRaisesRegex(backend.BackendError, "duplicate rule"):
            self.apply()

    def test_output_link_does_not_create_metadata_in_foreign_tree(self):
        foreign = self.root / "foreign"
        foreign.mkdir()
        output = self.root / "out"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(output), str(foreign)],
                           check=True, capture_output=True)
        else:
            output.symlink_to(foreign, target_is_directory=True)
        with self.assertRaisesRegex(backend.BackendError, "symlink"):
            self.apply()
        self.assertEqual(list(foreign.iterdir()), [])

    def test_rolls_back_a_commit_failure_and_can_retry(self):
        self.assertTrue(self.apply())
        self.rule("a", "Changed")
        original = backend._write_atomic
        calls = [0]
        def fail_once(*args):
            calls[0] += 1
            if calls[0] == 3:
                raise OSError("injected after a successful replacement")
            return original(*args)
        backend._write_atomic = fail_once
        try:
            with self.assertRaises(OSError):
                self.apply()
        finally:
            backend._write_atomic = original
        self.assertIn("Hello", (self.root / "out/AGENTS.md").read_text())
        self.assertTrue(self.apply())
        self.assertIn("Changed", (self.root / "out/AGENTS.md").read_text())

    def test_conflicting_shared_output_is_explicit(self):
        # Root rules make both Codex and Grok emit AGENTS.md.  The normal
        # shared case is byte-identical and therefore accepted.
        (self.src / "rules/a.md").unlink()
        self.rule("root", "Shared")
        path = self.src / "rules/root.md"
        path.write_text("---\ndescription: root\nroot: true\n---\n# Shared\n")
        with self.assertRaisesRegex(backend.BackendError, "Grok also discovers"):
            self.apply()
        data = json.loads(self.config.read_text())
        data["targets"] = ["codexcli", "grokcli"]
        self.config.write_text(json.dumps(data))
        self.assertTrue(self.apply())
        self.assertIn("Shared", (self.root / "out/AGENTS.md").read_text())

        second = self.root / "conflict"
        (second / "rules").mkdir(parents=True)
        (second / "rules/codex.md").write_text("---\ndescription: codex\nroot: true\ntargets: [codexcli]\n---\n# Codex\n")
        (second / "rules/grok.md").write_text("---\ndescription: grok\nroot: true\ntargets: [grokcli]\n---\n# Grok\n")
        # Use a separate config because roots must not silently overlay.
        self.write_config(["conflict"])
        with self.assertRaisesRegex(backend.BackendError, "shared-output conflict"):
            self.apply()

    def test_global_uses_isolated_home_output_tree(self):
        data = json.loads(self.config.read_text())
        data["global"] = True
        self.config.write_text(json.dumps(data))
        self.assertTrue(self.apply())
        self.assertTrue((self.root / "out/.codex/AGENTS.md").is_file())

    def test_opencode_root_generation_update_delete_noop_check_and_global(self):
        data = json.loads(self.config.read_text())
        data["targets"] = ["opencode"]
        self.config.write_text(json.dumps(data))
        (self.src / "rules/a.md").write_text("---\ndescription: root\nroot: true\n---\n# OpenCode\n")
        self.assertTrue(self.apply())
        out = self.root / "out"
        self.assertTrue((out / "AGENTS.md").is_file())
        self.assertTrue((out / ".opencode/skills/demo/SKILL.md").is_file())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        mtime = (out / "AGENTS.md").stat().st_mtime_ns
        self.assertFalse(self.apply())
        self.assertEqual(mtime, (out / "AGENTS.md").stat().st_mtime_ns)
        self.rule("a", "Updated OpenCode")
        (self.src / "rules/a.md").write_text("---\ndescription: root\nroot: true\n---\n# Updated OpenCode\n")
        self.assertTrue(self.apply())
        self.assertIn("Updated OpenCode", (out / "AGENTS.md").read_text())
        (self.src / "rules/a.md").unlink()
        self.assertTrue(self.apply())
        self.assertFalse((out / "AGENTS.md").exists())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        data["global"] = True
        data["output_root"] = "global-out"
        self.config.write_text(json.dumps(data))
        out = self.root / "global-out"
        self.rule("global", "Global OpenCode")
        (self.src / "rules/global.md").write_text("---\ndescription: global\nroot: true\n---\n# Global OpenCode\n")
        self.assertTrue(self.apply())
        self.assertTrue((out / ".config/opencode/AGENTS.md").is_file())
        self.assertTrue((out / ".config/opencode/skills/demo/SKILL.md").is_file())

    def test_opencode_rejects_nonroot_settings_and_memories_before_output_write(self):
        data = json.loads(self.config.read_text())
        data["targets"] = ["opencode"]
        self.config.write_text(json.dumps(data))
        out = self.root / "out"
        out.mkdir()
        sentinel = out / "keep.txt"
        sentinel.write_text("keep")
        with self.assertRaisesRegex(backend.BackendError, "unsupported path.*opencode"):
            self.apply()
        self.assertEqual(sentinel.read_text(), "keep")
        self.assertFalse((out / backend.MANIFEST).exists())

    def test_opencode_allowlist_is_root_only_and_has_no_settings_or_memory_prefixes(self):
        self.assertTrue(backend._allowed("opencode", "AGENTS.md"))
        self.assertTrue(backend._allowed("opencode", ".opencode/skills/demo/SKILL.md"))
        self.assertTrue(backend._allowed("opencode", ".config/opencode/AGENTS.md", True))
        self.assertTrue(backend._allowed("opencode", ".config/opencode/skills/demo/SKILL.md", True))
        for rel in ("opencode.json", "opencode.jsonc", ".opencode/memories/a.md",
                    ".opencode/skills-copy/a.md", ".config/opencode.jsonc",
                    ".config/opencode/memories/a.md", ".config/opencode/skills-copy/a.md"):
            self.assertFalse(backend._allowed("opencode", rel, rel.startswith(".config/")))

    def test_opencode_unowned_external_edit_and_junction_are_refused(self):
        data = json.loads(self.config.read_text())
        data["targets"] = ["opencode"]
        self.config.write_text(json.dumps(data))
        (self.src / "rules/a.md").write_text("---\ndescription: root\nroot: true\n---\n# OpenCode\n")
        out = self.root / "out"
        out.mkdir()
        (out / "AGENTS.md").write_text("mine")
        with self.assertRaisesRegex(backend.BackendError, "unowned file"):
            self.apply()
        (out / "AGENTS.md").unlink()
        self.assertTrue(self.apply())
        (out / "AGENTS.md").write_text("edited")
        with self.assertRaisesRegex(backend.BackendError, "externally modified"):
            self.apply()
        foreign = self.root / "foreign"
        foreign.mkdir()
        linked = self.root / "linked-out"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(linked), str(foreign)], check=True, capture_output=True)
        else:
            linked.symlink_to(foreign, target_is_directory=True)
        data["output_root"] = "linked-out"
        self.config.write_text(json.dumps(data))
        with self.assertRaisesRegex(backend.BackendError, "symlink or junction"):
            self.apply()

    def test_hard_exit_transaction_recovers_before_retry(self):
        self.assertTrue(self.apply())
        (self.src / "rules/a.md").unlink()
        self.rule("b", "After crash")
        self.skill("new", "New skill")
        script = """
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location('backend', sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
old = m._write_atomic; count = [0]
def crash(*args):
    old(*args); count[0] += 1
    if count[0] == 2: os._exit(23)
m._write_atomic = crash
m.apply(sys.argv[2], sys.argv[3])
"""
        child_env = os.environ.copy()
        result = subprocess.run([sys.executable, "-B", "-c", script, str(ROOT / "bin/rulesync_backend.py"), str(self.config), str(RULESYNC)], env=child_env)
        self.assertEqual(result.returncode, 23)
        with self.assertRaisesRegex(backend.BackendError, "pending Rulesync transaction"):
            backend.check(self.config, str(RULESYNC))
        self.assertTrue(self.apply())
        self.assertIn("After crash", (self.root / "out/AGENTS.md").read_text())
        self.assertTrue((self.root / "out/.agents/skills/new/SKILL.md").is_file())

    def test_hard_exit_inside_atomic_write_recovers_without_manual_cleanup(self):
        config = backend._load_config(self.config)
        mode = 0o666 if os.name == "nt" else 0o644
        script = """
import importlib.util, json, os, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location('backend', sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
out = Path(sys.argv[2]); config = m._load_config(sys.argv[3])
desired = {rel: (data.encode(), int(sys.argv[5])) for rel, data in json.loads(sys.argv[4]).items()}
replace = os.replace
def killed(source, target):
    if Path(target).name == 'SKILL.md': os._exit(23)
    replace(source, target)
m.os.replace = killed
m._apply_reconcile(out, desired, m._read_manifest(out, config))
"""
        for name, second in (("new skill", {".agents/skills/demo/SKILL.md": "v1", ".agents/skills/new/SKILL.md": "n1"}),
                             ("updated skill", {".agents/skills/demo/SKILL.md": "v2"})):
            with self.subTest(name):
                out = self.root / name.replace(" ", "-")
                out.mkdir()
                backend._apply_reconcile(out, {".agents/skills/demo/SKILL.md": (b"v1", mode)}, {})
                unrelated = out / ".AGENTS.md.rulesync-tmp-abcd1234"
                unrelated.write_text("not journaled")
                result = subprocess.run([sys.executable, "-B", "-c", script, str(ROOT / "bin/rulesync_backend.py"), str(out),
                                         str(self.config), json.dumps(second), str(mode)])
                self.assertEqual(result.returncode, 23)
                self.assertTrue(any(".rulesync-tmp-" in path.name for path in (out / ".agents/skills").rglob("*")))
                desired = {rel: (data.encode(), mode) for rel, data in second.items()}
                with backend._output_lock(out):
                    backend._recover(out, config)
                    owned = backend._validate_reconcile(out, desired, backend._read_manifest(out, config), config)
                    self.assertTrue(backend._apply_reconcile(out, desired, owned))
                self.assertFalse(any(".rulesync-tmp-" in path.name for path in (out / ".agents/skills").rglob("*")))
                self.assertTrue(unrelated.is_file())
                for rel, data in second.items():
                    self.assertEqual((out / rel).read_text(), data)


    def test_retired_skill_actual_generation_can_readd(self):
        self.skill("generic", "Retained")
        support = self.src / "skills/demo/references/deep/example.md"
        support.parent.mkdir(parents=True)
        support.write_text("nested support")
        self.assertTrue(self.apply())
        out = self.root / "out"
        native = out / ".agents/skills"
        (native / "unrelated").mkdir()
        saved = {p.relative_to(out): p.read_bytes() for p in out.rglob("*") if p.is_file() and "/demo/" in p.as_posix()}
        shutil.rmtree(self.src / "skills/demo")
        self.assertTrue(self.apply())
        for prefix in (".agents", ".claude", ".grok"):
            self.assertTrue((out / prefix / "skills/demo").is_dir())
            self.assertFalse(any(p.is_file() for p in (out / prefix / "skills/demo").rglob("*")))
            self.assertTrue((out / prefix / "skills/generic/SKILL.md").is_file())
        self.assertTrue((native / "unrelated").is_dir())
        self.skill("demo", "Demo")
        support.parent.mkdir(parents=True)
        support.write_text("nested support")
        self.assertTrue(self.apply())
        for rel, data in saved.items():
            self.assertEqual((out / rel).read_bytes(), data)
        self.assertEqual((native / "demo/tool.sh").stat().st_mode & 0o777,
                         (self.src / "skills/demo/tool.sh").stat().st_mode & 0o777)
        self.assertTrue(backend.check(self.config, str(RULESYNC)))

    def absent_retired_skill_fixture(self):
        data = json.loads(self.config.read_text())
        data["targets"] = ["codexcli"]
        self.config.write_text(json.dumps(data))
        agents = self.src / "skills/demo/agents"
        agents.mkdir(parents=True, exist_ok=True)
        (agents / "support.md").write_text("Demo support\n")
        self.assertTrue(self.apply())
        shutil.rmtree(self.src / "skills/demo")
        self.assertTrue(self.apply())
        out = self.root / "out"
        root = out / ".agents/skills/demo"
        manifest = out / backend.MANIFEST
        self.assertEqual({entry["path"] for entry in json.loads(manifest.read_text())["skill_directories"][0]["directories"]},
                         {".agents/skills/demo", ".agents/skills/demo/agents"})
        shutil.rmtree(root)
        return out, root, manifest

    def test_apply_retires_absent_deselected_tree_and_check_stays_readonly(self):
        out, root, manifest = self.absent_retired_skill_fixture()
        before = manifest.read_bytes()
        with self.assertRaisesRegex(backend.BackendError, "owned skill directory is not plain"):
            backend.check(self.config, str(RULESYNC))
        self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse((out / backend.JOURNAL).exists())
        self.assertEqual(self.preview_matches_apply(), {"changes": [], "manifest": True})
        self.assertNotIn("skill_directories", json.loads(manifest.read_text()))
        self.assertFalse(root.exists())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        self.assertFalse(self.apply())
        root.mkdir()
        self.skill("demo", "Demo")
        retired_manifest = manifest.read_bytes()
        with self.assertRaisesRegex(backend.BackendError, "unowned same-name skill"):
            self.apply()
        self.assertEqual(manifest.read_bytes(), retired_manifest)
        self.assertEqual(list(root.iterdir()), [])

    def test_absent_retirement_requires_zero_desired_and_owned_files(self):
        out, root, manifest = self.absent_retired_skill_fixture()
        before = manifest.read_bytes()
        self.skill("demo", "Demo")
        with self.assertRaisesRegex(backend.BackendError, "owned skill directory is not plain"):
            self.apply()
        self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse(root.exists())
        self.assertTrue((self.src / "skills/demo/SKILL.md").is_file())
        shutil.rmtree(self.src / "skills/demo")
        self.assertTrue(self.apply())
        self.skill("demo", "Demo")
        self.assertTrue(self.apply())
        shutil.rmtree(root)
        shutil.rmtree(self.src / "skills/demo")
        before = manifest.read_bytes()
        with self.assertRaisesRegex(backend.BackendError, "externally modified owned file"):
            self.apply()
        self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse(root.exists())

    def test_absent_retirement_preserves_present_records_and_refuses_foreign_tree(self):
        out, root, manifest = self.absent_retired_skill_fixture()
        record = json.loads(manifest.read_text())["skill_directories"][0]
        self.assertEqual([set(entry) for entry in record["directories"]], [{"path"}, {"path"}])
        root.mkdir()
        (root / "agents").mkdir()
        before = manifest.read_bytes()
        # Path-only skill_directories accepts an empty recreated plain directory tree with a new inode.
        self.assertFalse(self.apply())
        self.assertEqual(manifest.read_bytes(), before)
        shutil.rmtree(root)
        self.assertTrue(self.apply())
        self.skill("demo", "Demo")
        self.assertTrue(self.apply())
        shutil.rmtree(self.src / "skills/demo")
        self.assertTrue(self.apply())
        before = manifest.read_bytes()
        identities = {path: path.stat().st_ino for path in (root,)}
        self.assertFalse(self.apply())
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual({path: path.stat().st_ino for path in identities}, identities)
        foreign = root / "foreign.txt"
        foreign.write_text("foreign")
        with self.assertRaisesRegex(backend.BackendError, "unowned contents"):
            self.apply()
        self.assertEqual(foreign.read_text(), "foreign")
        self.assertEqual(manifest.read_bytes(), before)
        foreign.unlink()
        foreign.mkdir()
        with self.assertRaisesRegex(backend.BackendError, "unowned directory"):
            self.apply()
        self.assertTrue(foreign.is_dir())
        self.assertEqual(manifest.read_bytes(), before)

    def test_absent_retirement_refuses_parent_link(self):
        out, root, manifest = self.absent_retired_skill_fixture()
        parent = root.parent
        saved = parent.with_name("saved-skills")
        parent.rename(saved)
        foreign = self.root / "foreign"
        foreign.mkdir()
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(parent), str(foreign)], check=True, capture_output=True)
        else:
            parent.symlink_to(foreign, target_is_directory=True)
        before = manifest.read_bytes()
        with self.assertRaisesRegex(backend.BackendError, "retired skill ancestor is not plain"):
            self.apply()
        self.assertEqual(manifest.read_bytes(), before)
        self.assertEqual(list(foreign.iterdir()), [])
        self.assertFalse((out / backend.JOURNAL).exists())

    def test_absent_retirement_refuses_mounted_ancestor_below_output(self):
        out, root, manifest = self.absent_retired_skill_fixture()
        before = manifest.read_bytes()
        original = os.path.ismount
        def mounted(path):
            return path == root.parent or original(path)
        with patch.object(backend.os.path, "ismount", mounted):
            with self.assertRaisesRegex(backend.BackendError, "retired skill ancestor is mounted"):
                self.apply()
        self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse(root.exists())
        self.assertFalse((out / backend.JOURNAL).exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux mountinfo only")
    def test_absent_retirement_refuses_same_device_bind_mount_with_escaped_path(self):
        out, root, manifest = self.absent_retired_skill_fixture()
        before = manifest.read_bytes()
        original = Path.read_text
        mountpoint = str(root.parent).replace("\\", "\\134").replace(" ", "\\040")
        def mounted(path, *args, **kwargs):
            if path == Path("/proc/self/mountinfo"):
                return f"123 456 0:1 / {mountpoint} rw - tmpfs tmpfs rw\n"
            return original(path, *args, **kwargs)
        with patch.object(Path, "read_text", mounted), patch.object(backend.os.path, "ismount", return_value=False):
            with self.assertRaisesRegex(backend.BackendError, "retired skill ancestor is mounted"):
                self.apply()
        self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse(root.exists())
        self.assertFalse((out / backend.JOURNAL).exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux mountinfo only")
    def test_absent_retirement_refuses_unreadable_or_malformed_mountinfo(self):
        out, root, manifest = self.absent_retired_skill_fixture()
        before = manifest.read_bytes()
        original = Path.read_text
        for content, expected in ((None, "cannot inspect retired skill directory"),
                                  ("malformed", "invalid Linux mount information"),
                                  ("", "invalid Linux mount information")):
            with self.subTest(content=content):
                def unreadable(path, *args, **kwargs):
                    if path == Path("/proc/self/mountinfo"):
                        if content is None:
                            raise PermissionError("mountinfo denied")
                        return content
                    return original(path, *args, **kwargs)
                with patch.object(Path, "read_text", unreadable):
                    with self.assertRaisesRegex(backend.BackendError, expected):
                        self.apply()
                self.assertEqual(manifest.read_bytes(), before)
                self.assertFalse(root.exists())
                self.assertFalse((out / backend.JOURNAL).exists())

    def test_absent_retirement_permission_failure_is_not_absence(self):
        out, root, manifest = self.absent_retired_skill_fixture()
        before = manifest.read_bytes()
        original = Path.lstat
        def denied(path, *args, **kwargs):
            if path == root / "agents":
                raise PermissionError("denied descendant")
            return original(path, *args, **kwargs)
        with patch.object(Path, "lstat", denied):
            with self.assertRaisesRegex(backend.BackendError, "cannot inspect retired skill directory.*denied descendant"):
                self.apply()
        self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse(root.exists())
        self.assertFalse((out / backend.JOURNAL).exists())

    def test_absent_retirement_rechecks_recorded_descendants(self):
        out, root, manifest = self.absent_retired_skill_fixture()
        before = manifest.read_bytes()
        original = Path.lstat
        def descendant_present(path, *args, **kwargs):
            if path == root / "agents":
                return original(root.parent)
            return original(path, *args, **kwargs)
        with patch.object(Path, "lstat", descendant_present):
            with self.assertRaisesRegex(backend.BackendError, "retired skill directory is not absent"):
                self.apply()
        self.assertEqual(manifest.read_bytes(), before)
        self.assertFalse(root.exists())

    def test_absent_retirement_transaction_rechecks_tree_and_parent_identity(self):
        for replace_parent in (False, True):
            with self.subTest(replace_parent=replace_parent):
                out, root, manifest = self.absent_retired_skill_fixture()
                before = manifest.read_bytes()
                original = backend._write_atomic
                def race(path, *args):
                    original(path, *args)
                    if path.name == backend.JOURNAL:
                        if replace_parent:
                            root.parent.rename(root.parent.with_name("old-skills"))
                            root.parent.mkdir()
                        else:
                            root.mkdir()
                with patch.object(backend, "_write_atomic", race):
                    with self.assertRaisesRegex(backend.BackendError, "retired skill directory ancestry changed"):
                        self.apply()
                self.assertEqual(manifest.read_bytes(), before)
                self.assertFalse((out / backend.JOURNAL).exists())
                self.assertEqual(list(root.iterdir()) if root.exists() else list(root.parent.iterdir()), [])
                shutil.rmtree(out)
                self.skill("demo", "Demo")

    def test_absent_retirement_crash_after_manifest_recovers_before_retry(self):
        out, root, manifest = self.absent_retired_skill_fixture()
        before = manifest.read_bytes()
        self.rule("a", "After retirement crash")
        script = """
import importlib.util, os, pathlib, sys
spec = importlib.util.spec_from_file_location('backend', sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
old = pathlib.Path.unlink
def crash(path, *args, **kwargs):
    if path.name == m.JOURNAL: os._exit(23)
    return old(path, *args, **kwargs)
pathlib.Path.unlink = crash
m.apply(sys.argv[2], sys.argv[3])
"""
        result = subprocess.run([sys.executable, "-B", "-c", script, str(ROOT / "bin/rulesync_backend.py"), str(self.config), str(RULESYNC)])
        self.assertEqual(result.returncode, 23)
        self.assertNotIn("skill_directories", json.loads(manifest.read_text()))
        with self.assertRaisesRegex(backend.BackendError, "pending Rulesync transaction"):
            backend.check(self.config, str(RULESYNC))
        original = backend._validate_reconcile
        recovered = []
        def validate(*args, **kwargs):
            recovered.append(manifest.read_bytes())
            return original(*args, **kwargs)
        with patch.object(backend, "_validate_reconcile", validate):
            self.assertTrue(self.apply())
        self.assertEqual(recovered, [before])
        self.assertFalse(root.exists())
        self.assertFalse((out / backend.JOURNAL).exists())
        self.assertIn("After retirement crash", (out / "AGENTS.md").read_text())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))

    def removed_skill_fixture(self):
        out = self.root / "transaction"
        out.mkdir()
        plain_mode = 0o666 if os.name == "nt" else 0o644
        executable_mode = 0o666 if os.name == "nt" else 0o755
        desired = {".agents/skills/category/demo/SKILL.md": (b"skill", plain_mode),
                   ".agents/skills/category/demo/references/deep.txt": (b"support", executable_mode),
                   ".agents/skills/category/other/SKILL.md": (b"retained", plain_mode)}
        backend._apply_reconcile(out, desired, {})
        root = out / ".agents/skills/category/demo"
        if os.name != "nt":
            root.chmod(0o750)
            (root / "references").chmod(0o710)
        owned = {rel: {"sha256": backend._digest(data), "mode": mode} for rel, (data, mode) in desired.items()}
        retained = {rel: value for rel, value in desired.items() if "/other/" in rel}
        return out, root, desired, owned, retained

    def test_retired_skill_foreign_empty_directory_blocks_and_rolls_back(self):
        out, root, desired, owned, retained = self.removed_skill_fixture()
        (root / "unowned-empty").mkdir()
        modes = {p: p.stat().st_mode & 0o777 for p in (root, root / "references")}
        with self.assertRaisesRegex(backend.BackendError, "unowned directory"):
            backend._apply_reconcile(out, retained, owned)
        for rel, (data, mode) in desired.items():
            self.assertEqual((out / rel).read_bytes(), data)
            self.assertEqual((out / rel).stat().st_mode & 0o777, mode)
        for directory, mode in modes.items():
            self.assertEqual(directory.stat().st_mode & 0o777, mode)
        self.assertTrue((root / "unowned-empty").is_dir())
        self.assertFalse((out / backend.JOURNAL).exists())

    def test_retired_skill_unowned_file_and_fresh_empty_skill_refused(self):
        out, root, desired, owned, retained = self.removed_skill_fixture()
        config = backend._load_config(self.config)
        (root / "foreign.txt").write_text("foreign")
        with self.assertRaisesRegex(backend.BackendError, "unowned contents"):
            backend._validate_reconcile(out, retained, owned, config)
        self.assertEqual((root / "foreign.txt").read_text(), "foreign")
        (root / "foreign.txt").unlink()
        backend._apply_reconcile(out, retained, owned)
        shutil.rmtree(root)
        root.mkdir()
        with self.assertRaisesRegex(backend.BackendError, "unowned same-name"):
            backend._validate_reconcile(out, desired, {rel: owned[rel] for rel in retained}, config)

    def test_retired_skill_crash_after_manifest_recovers_ownership_and_files(self):
        out, root, desired, owned, retained = self.removed_skill_fixture()
        modes = {p.relative_to(out).as_posix(): p.stat().st_mode & 0o777 for p in (root, root / "references")}
        script = """
import importlib.util, json, os, pathlib, sys
spec = importlib.util.spec_from_file_location('backend', sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
old = pathlib.Path.unlink
def crash(path, *args, **kwargs):
    if path.name == m.JOURNAL: os._exit(23)
    return old(path, *args, **kwargs)
pathlib.Path.unlink = crash
out = pathlib.Path(sys.argv[2])
owned = json.loads(sys.argv[3])
retained_path = '.agents/skills/category/other/SKILL.md'
retained = {retained_path: (b'retained', owned[retained_path]['mode'])}
m._apply_reconcile(out, retained, owned)
"""
        result = subprocess.run([sys.executable, "-B", "-c", script, str(ROOT / "bin/rulesync_backend.py"), str(out), json.dumps(owned)])
        self.assertEqual(result.returncode, 23)
        self.assertTrue(root.exists())
        backend._recover(out, backend._load_config(self.config))
        for rel, (data, mode) in desired.items():
            self.assertEqual((out / rel).read_bytes(), data)
            self.assertEqual((out / rel).stat().st_mode & 0o777, mode)
        for rel, mode in modes.items():
            self.assertEqual((out / rel).stat().st_mode & 0o777, mode)
        self.assertFalse((out / backend.JOURNAL).exists())

    def test_retired_skill_path_only_recreation_and_bad_manifest_refused(self):
        out, root, desired, owned, retained = self.removed_skill_fixture()
        backend._apply_reconcile(out, retained, owned)
        config = backend._load_config(self.config)
        value = json.loads((out / backend.MANIFEST).read_text())
        for entry in value["skill_directories"][0]["directories"]:
            self.assertEqual(set(entry), {"path"})
        state = backend._read_manifest(out, config)
        # Missing recorded subdirectory is still refused.
        moved = root.with_name("original")
        root.rename(moved)
        root.mkdir()
        with self.assertRaisesRegex(backend.BackendError, "owned skill directory is not plain"):
            backend._validate_reconcile(out, desired, state, config)
        # Recreating the full empty plain directory tree (new inode) passes and allows re-add.
        (root / "references").mkdir()
        backend._validate_reconcile(out, desired, state, config)
        shutil.rmtree(root)
        moved.rename(root)
        # Invalid paths and unexpected keys are still refused.
        for replacement in (
                {"path": ".agents/skills"},
                {"path": "../escape"},
                {"path": ".agents/skills/category/demo", "extra": 1},
                {"path": ".agents/skills/category/demo", "inode": 42}):
            changed = json.loads(json.dumps(value))
            changed["skill_directories"][0]["directories"][0] = replacement
            (out / backend.MANIFEST).write_text(json.dumps(changed))
            with self.assertRaisesRegex(backend.BackendError, "invalid ownership manifest"):
                backend._read_manifest(out, config)

    def test_retired_skill_partial_support_removal_then_full_removal_readd(self):
        out, root, desired, owned, retained = self.removed_skill_fixture()
        config = backend._load_config(self.config)
        without_support = {rel: value for rel, value in desired.items() if not rel.endswith("deep.txt")}
        backend._apply_reconcile(out, without_support, owned)
        first = backend._read_manifest(out, config)
        self.assertTrue((root / "references").is_dir())
        self.assertFalse(backend._apply_reconcile(out, without_support, first))
        backend._validate_reconcile(out, retained, first, config)
        backend._apply_reconcile(out, retained, first)
        removed = backend._read_manifest(out, config)
        backend._validate_reconcile(out, desired, removed, config)
        backend._apply_reconcile(out, desired, removed)
        readded = backend._read_manifest(out, config)
        self.assertFalse(backend._apply_reconcile(out, desired, readded))
        for rel, (data, mode) in desired.items():
            self.assertEqual((out / rel).read_bytes(), data)
            self.assertEqual((out / rel).stat().st_mode & 0o777, mode)

    def test_retired_skill_new_support_directory_is_immediately_idempotent(self):
        out, root, desired, owned, retained = self.removed_skill_fixture()
        data = json.loads(self.config.read_text())
        data["output_root"] = str(out)
        self.config.write_text(json.dumps(data))
        config = backend._load_config(self.config)
        without_support = {rel: value for rel, value in desired.items() if not rel.endswith("deep.txt")}
        backend._apply_reconcile(out, without_support, owned)
        state = backend._read_manifest(out, config)
        expanded = dict(without_support)
        plain_mode = 0o666 if os.name == "nt" else 0o644
        expanded[".agents/skills/category/demo/new/nested.txt"] = (b"new support", plain_mode)
        backend._validate_reconcile(out, expanded, state, config)
        backend._apply_reconcile(out, expanded, state)
        state = backend._read_manifest(out, config)
        from unittest.mock import patch
        with patch.object(backend, "_generate", return_value=expanded):
            self.assertTrue(backend.check(self.config, str(RULESYNC)))
            self.assertFalse(self.apply())
        backend._apply_reconcile(out, without_support, state)
        state = backend._read_manifest(out, config)
        backend._apply_reconcile(out, retained, state)
        state = backend._read_manifest(out, config)
        backend._validate_reconcile(out, expanded, state, config)
        backend._apply_reconcile(out, expanded, state)
        self.assertEqual((root / "new/nested.txt").read_bytes(), b"new support")
        self.assertFalse(backend._apply_reconcile(out, expanded, backend._read_manifest(out, config)))

    def test_retired_skill_noop_foreign_contents_and_links_refused(self):
        out, root, desired, owned, retained = self.removed_skill_fixture()
        backend._apply_reconcile(out, retained, owned)
        config = backend._load_config(self.config)
        state = backend._read_manifest(out, config)
        self.assertFalse(backend._apply_reconcile(out, retained, state))
        foreign = root / "foreign.txt"
        foreign.write_text("foreign")
        with self.assertRaisesRegex(backend.BackendError, "unowned contents"):
            backend._validate_reconcile(out, desired, state, config)
        self.assertEqual(foreign.read_text(), "foreign")
        foreign.unlink()
        foreign.mkdir()
        with self.assertRaisesRegex(backend.BackendError, "unowned directory"):
            backend._validate_reconcile(out, desired, state, config)
        foreign.rmdir()
        target = self.root / "foreign-target"
        target.mkdir()
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(foreign), str(target)], check=True, capture_output=True)
        else:
            foreign.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(backend.BackendError, "symlink or junction"):
            backend._validate_reconcile(out, desired, state, config)
        self.assertTrue(target.is_dir())

    def test_retired_skill_manifest_cleanup_failure_rolls_back(self):
        from unittest.mock import patch
        out, root, desired, owned, retained = self.removed_skill_fixture()
        manifest_before = (out / backend.MANIFEST).read_bytes()
        identities = {path: (path.stat().st_dev, path.stat().st_ino, path.stat().st_mode) for path in (root, root / "references")}
        original = Path.unlink
        calls = [0]
        def fail_once(path, *args, **kwargs):
            if path.name == backend.JOURNAL:
                calls[0] += 1
                if calls[0] == 1:
                    raise OSError("cleanup failure")
            return original(path, *args, **kwargs)
        with patch.object(Path, "unlink", fail_once):
            with self.assertRaisesRegex(OSError, "cleanup failure"):
                backend._apply_reconcile(out, retained, owned)
        self.assertEqual((out / backend.MANIFEST).read_bytes(), manifest_before)
        for path, identity in identities.items():
            self.assertEqual((path.stat().st_dev, path.stat().st_ino, path.stat().st_mode), identity)
        for rel, (data, mode) in desired.items():
            self.assertEqual((out / rel).read_bytes(), data)
        self.assertFalse((out / backend.JOURNAL).exists())

    def handover_plan(self, files, backup=None, output=None, desired=None):
        output = output or (self.root / "out")
        backup = backup or (self.root / "handover-backup")
        if desired is None:
            desired = backend._generate(backend._load_config(self.config), str(RULESYNC))
        entries = []
        for path in files:
            entries.append({"path": path.relative_to(output).as_posix(),
                            "sha256": backend._digest(path.read_bytes()),
                            "mode": path.stat().st_mode & 0o777})
        plan = self.root / "handover-plan.json"
        plan.write_text(json.dumps({"version": 1, "output_root": str(output),
                                    "files": entries,
                                    "evidence": "old writer stopped; handwritten source preserved",
                                    "backup_root": str(backup),
                                    "desired_sha256": backend._digest(backend._manifest_bytes(desired))}))
        return plan, backup

    def test_handover_real_generation_preserves_before_state_and_then_checks(self):
        config = backend._load_config(self.config)
        desired = backend._generate(config, str(RULESYNC))
        out = self.root / "out"
        legacy = []
        for rel, (data, mode) in desired.items():
            path = out / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"legacy " + data)
            path.chmod(0o644)
            legacy.append(path)
        plan, backup = self.handover_plan(legacy)
        self.assertTrue(backend.handover(self.config, plan, str(RULESYNC)))
        self.assertTrue((backup / "before/AGENTS.md").read_bytes().startswith(b"legacy "))
        if os.name != "nt":
            self.assertEqual((backup / "before/AGENTS.md").stat().st_mode & 0o777, 0o644)
        self.assertEqual((backup / "plan.json").read_bytes(), plan.read_bytes())
        self.assertTrue((backup / "config.json").is_file())
        self.assertTrue((backup / "desired-ownership.json").is_file())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        self.assertFalse(backend.apply(self.config, str(RULESYNC)))
        with self.assertRaisesRegex(backend.BackendError, "existing ownership manifest"):
            backend.handover(self.config, plan, str(RULESYNC))

    def test_handover_allows_reviewed_stale_claude_and_rejects_bad_or_unreviewed_state(self):
        out = self.root / "out"
        out.mkdir()
        agents, claude = out / "AGENTS.md", out / "CLAUDE.md"
        agents.write_text("old agents")
        agents.chmod(0o644)
        claude.write_text("old claude")
        claude.chmod(0o600)
        plan, backup = self.handover_plan([agents, claude], desired={"AGENTS.md": (b"new agents", 0o755)})
        original = backend._generate
        backend._generate = lambda config, executable: {"AGENTS.md": (b"new agents", 0o755)}
        try:
            self.assertTrue(backend.handover(self.config, plan, str(RULESYNC)))
        finally:
            backend._generate = original
        self.assertEqual(agents.read_bytes(), b"new agents")
        if os.name != "nt":
            self.assertEqual(agents.stat().st_mode & 0o777, 0o755)
        self.assertFalse(claude.exists())
        self.assertEqual((backup / "before/CLAUDE.md").read_text(), "old claude")

        second = self.root / "second-out"
        second.mkdir()
        foreign = second / "AGENTS.md"
        foreign.write_text("foreign")
        bad_plan, _ = self.handover_plan([], self.root / "other-backup", second, {"AGENTS.md": (b"new", 0o600)})
        data = json.loads(self.config.read_text()); data["output_root"] = "second-out"; self.config.write_text(json.dumps(data))
        backend._generate = lambda config, executable: {"AGENTS.md": (b"new", 0o600)}
        try:
            with self.assertRaisesRegex(backend.BackendError, "unowned file"):
                backend.handover(self.config, bad_plan, str(RULESYNC))
        finally:
            backend._generate = original

    def test_handover_preserves_an_edit_that_races_backup_completion(self):
        out = self.root / "out"
        out.mkdir()
        agents = out / "AGENTS.md"
        agents.write_text("old")
        plan, backup = self.handover_plan([agents], desired={"AGENTS.md": (b"new", 0o600)})
        original_generate, original_backup = backend._generate, backend._write_handover_backup
        backend._generate = lambda config, executable: {"AGENTS.md": (b"new", 0o600)}
        def edit_after_backup(*args):
            original_backup(*args)
            agents.write_text("racing user edit")
        backend._write_handover_backup = edit_after_backup
        try:
            with self.assertRaisesRegex(backend.BackendError, "externally modified"):
                backend.handover(self.config, plan, str(RULESYNC))
        finally:
            backend._generate, backend._write_handover_backup = original_generate, original_backup
        self.assertEqual(agents.read_text(), "racing user edit")
        self.assertTrue((backup / "before/AGENTS.md").is_file())

    def test_handover_rejects_wrong_root_metadata_symlink_and_backup_collision(self):
        out = self.root / "out"
        out.mkdir()
        agents = out / "AGENTS.md"
        agents.write_text("old")
        plan, backup = self.handover_plan([agents])
        data = json.loads(plan.read_text())
        data["output_root"] = str(self.root / "wrong")
        plan.write_text(json.dumps(data))
        with self.assertRaisesRegex(backend.BackendError, "output_root"):
            backend.handover(self.config, plan, str(RULESYNC))
        data["output_root"] = str(out)
        data["files"][0]["path"] = backend.MANIFEST
        plan.write_text(json.dumps(data))
        with self.assertRaisesRegex(backend.BackendError, "invalid handover plan"):
            backend.handover(self.config, plan, str(RULESYNC))
        data["files"][0]["path"] = "AGENTS.md"
        data["files"][0]["sha256"] = backend._digest(agents.read_bytes())
        data["files"][0]["mode"] = agents.stat().st_mode & 0o777
        plan.write_text(json.dumps(data))
        if os.name != "nt":
            linked = self.root / "linked-backup"
            linked.symlink_to(self.root, target_is_directory=True)
            data["backup_root"] = str(linked)
            plan.write_text(json.dumps(data))
            with self.assertRaisesRegex(backend.BackendError, "symlink"):
                backend.handover(self.config, plan, str(RULESYNC))
        data["backup_root"] = str(backup)
        plan.write_text(json.dumps(data))
        if os.name != "nt":
            metadata = out / backend.MANIFEST
            metadata.symlink_to(self.root / "missing-manifest")
            with self.assertRaisesRegex(backend.BackendError, "symlink"):
                backend.handover(self.config, plan, str(RULESYNC))
            metadata.unlink()
        backup.mkdir()
        with self.assertRaisesRegex(backend.BackendError, "backup already exists"):
            backend.handover(self.config, plan, str(RULESYNC))

    def recovery_fixture(self, current=b"before"):
        out = self.root / "recovery"
        out.mkdir()
        path = out / "AGENTS.md"
        path.write_bytes(current)
        mode = path.stat().st_mode & 0o777
        before, after = (b"before", mode), (b"after", mode)
        journal = backend._journal_bytes({path: before}, {path: after}, out, [])
        (out / backend.JOURNAL).write_bytes(journal)
        return out, path, journal, {"targets": ["codexcli"], "global": False}

    def test_recovery_before_state_preserves_file_identity(self):
        out, path, journal, config = self.recovery_fixture()
        identity = path.stat()
        with patch.object(backend, "_write_atomic", side_effect=PermissionError("replacement denied")):
            backend._recover(out, config)
        self.assertEqual(path.read_bytes(), b"before")
        self.assertEqual((path.stat().st_ino, path.stat().st_mtime_ns),
                         (identity.st_ino, identity.st_mtime_ns))
        self.assertFalse((out / backend.JOURNAL).exists())

    def test_recovery_restores_after_state(self):
        out, path, journal, config = self.recovery_fixture(b"after")
        backend._recover(out, config)
        self.assertEqual(path.read_bytes(), b"before")
        self.assertFalse((out / backend.JOURNAL).exists())

    def test_recovery_failure_retains_journal_and_can_resume(self):
        out, path, journal, config = self.recovery_fixture(b"after")
        second = out / ".claude/rules/a.md"
        second.parent.mkdir(parents=True)
        second.write_bytes(b"after")
        mode = second.stat().st_mode & 0o777
        journal = backend._journal_bytes(
            {path: (b"before", mode), second: (b"before", mode)},
            {path: (b"after", mode), second: (b"after", mode)}, out, [])
        (out / backend.JOURNAL).write_bytes(journal)
        write = backend._write_atomic
        def fail_second(target, *args):
            if target == second:
                raise PermissionError("recovery denied")
            write(target, *args)
        with patch.object(backend, "_write_atomic", side_effect=fail_second):
            with self.assertRaisesRegex(backend.BackendError, "recovery denied"):
                backend._recover(out, {"targets": ["codexcli", "claudecode"], "global": False})
        self.assertEqual(path.read_bytes(), b"before")
        self.assertEqual(second.read_bytes(), b"after")
        self.assertEqual((out / backend.JOURNAL).read_bytes(), journal)
        identity = path.stat()
        backend._recover(out, {"targets": ["codexcli", "claudecode"], "global": False})
        self.assertEqual(path.stat().st_ino, identity.st_ino)
        self.assertEqual(second.read_bytes(), b"before")
        self.assertFalse((out / backend.JOURNAL).exists())

    def test_recovery_refuses_later_user_edit(self):
        out, path, journal, config = self.recovery_fixture(b"user edit")
        with self.assertRaisesRegex(backend.BackendError, "external edit"):
            backend._recover(out, config)
        self.assertEqual(path.read_bytes(), b"user edit")
        self.assertEqual((out / backend.JOURNAL).read_bytes(), journal)

    def test_apply_reports_original_and_rollback_causes(self):
        out = self.root / "failed-apply"
        out.mkdir()
        path = out / "AGENTS.md"
        path.write_bytes(b"before")
        mode = path.stat().st_mode & 0o777
        other = out / ".claude/rules/a.md"
        other.parent.mkdir(parents=True)
        desired = {"AGENTS.md": (b"after", mode), ".claude/rules/a.md": (b"new", mode)}
        owned = {"AGENTS.md": {"sha256": backend._digest(b"before"), "mode": mode}}
        write = backend._write_atomic
        def fail(target, data, permissions):
            if target == other:
                raise PermissionError("original apply denied")
            if target == path and data == b"before":
                raise PermissionError("rollback restore denied")
            write(target, data, permissions)
        with patch.object(backend, "_write_atomic", side_effect=fail):
            with self.assertRaises(backend.BackendError) as caught:
                backend._apply_reconcile(out, desired, owned)
        self.assertIn("original apply denied", str(caught.exception))
        self.assertIn("rollback restore denied", str(caught.exception))
        self.assertIn("AGENTS.md", str(caught.exception))
        self.assertTrue((out / backend.JOURNAL).exists())
        backend._recover(out, {"targets": ["codexcli", "claudecode"], "global": False})
        self.assertEqual(path.read_bytes(), b"before")
        self.assertFalse(other.exists())
        self.assertFalse((out / backend.JOURNAL).exists())

    def legacy_skill_dir_manifest_fixture(self):
        out, root, desired, owned, retained = self.removed_skill_fixture()
        backend._apply_reconcile(out, retained, owned)
        manifest = out / backend.MANIFEST
        value = json.loads(manifest.read_text())
        device = root.stat().st_dev
        inode = root.stat().st_ino
        for record in value["skill_directories"]:
            for entry in record["directories"]:
                entry.update({"device": device + 1, "inode": inode + 99, "mode": 0o700})
        manifest.write_bytes((json.dumps(value, sort_keys=True, indent=2) + "\n").encode())
        config = backend._load_config(self.config)
        return out, root, desired, retained, manifest, config

    def test_legacy_skill_directories_pass_check_and_upgrade_to_path_only_on_apply(self):
        out, root, desired, retained, manifest, config = self.legacy_skill_dir_manifest_fixture()
        data = json.loads(self.config.read_text())
        data["output_root"] = str(out)
        self.config.write_text(json.dumps(data))
        with patch.object(backend, "_generate", return_value=retained):
            self.assertTrue(backend.check(self.config, str(RULESYNC)))
            self.assertTrue(self.apply())
            upgraded = json.loads(manifest.read_text())
            for record in upgraded["skill_directories"]:
                for entry in record["directories"]:
                    self.assertEqual(set(entry), {"path"})
            self.assertTrue(backend.check(self.config, str(RULESYNC)))
            self.assertFalse(self.apply())
        state = backend._validate_reconcile(out, desired, backend._read_manifest(out, config), config)
        self.assertTrue(backend._apply_reconcile(out, desired, state))
        self.assertEqual((root / "SKILL.md").read_bytes(), b"skill")

    def test_mounted_or_cross_device_skill_directory_is_refused(self):
        out, root, desired, retained, manifest, config = self.legacy_skill_dir_manifest_fixture()
        state = backend._read_manifest(out, config)
        with patch.object(backend, "_output_device", return_value=root.stat().st_dev + 2):
            with self.assertRaisesRegex(backend.BackendError, "owned skill directory is mounted"):
                backend._validate_reconcile(out, retained, state, config)
        with patch.object(backend.os.path, "ismount", return_value=True):
            with self.assertRaisesRegex(backend.BackendError, "owned skill directory is mounted"):
                backend._validate_reconcile(out, retained, state, config)

    def legacy_agy_fixture(self):
        data = json.loads(self.config.read_text())
        data.update({"global": True, "targets": ["antigravity-cli"]})
        self.config.write_text(json.dumps(data))
        config = backend._load_config(self.config)
        out = self.root / "agy-home"
        out.mkdir()
        mode = 0o666 if os.name == "nt" else 0o644
        current = {backend.AGY_SKILLS + "demo/SKILL.md": (b"current", mode)}
        legacy = {backend.AGY_LEGACY_SKILLS + "demo/SKILL.md": (b"legacy", mode),
                  backend.AGY_LEGACY_SKILLS + "demo/references/deep.md": (b"support", mode)}
        backend._apply_reconcile(out, {**current, **legacy}, {})
        owned = {rel: {"sha256": backend._digest(data), "mode": m} for rel, (data, m) in {**current, **legacy}.items()}
        # An earlier adapter retired the files but kept the empty tree and its record.
        with patch.object(backend, "AGY_LEGACY_SKILLS", "not-a-legacy-root/"):
            backend._apply_reconcile(out, current, owned)
        root = out / backend.AGY_LEGACY_SKILLS / "demo"
        self.assertTrue((root / "references").is_dir())
        return out, root, current, config

    def add_legacy_identities(self, out, device_delta=1, inode_delta=5):
        manifest = out / backend.MANIFEST
        value = json.loads(manifest.read_text())
        for record in value["skill_directories"]:
            for entry in record["directories"]:
                info = (out / entry["path"]).stat()
                entry["device"] = info.st_dev + device_delta
                entry["inode"] = info.st_ino + inode_delta
                entry["mode"] = stat.S_IMODE(info.st_mode) & 0o777
        manifest.write_bytes(json.dumps(value, sort_keys=True, indent=2).encode() + b"\n")

    def test_apply_removes_abandoned_legacy_agy_tree(self):
        out, root, current, config = self.legacy_agy_fixture()
        self.add_legacy_identities(out)  # legacy manifest from before migration / WSL restart
        state = backend._validate_reconcile(out, current, backend._read_manifest(out, config), config)
        abandoned = []
        backend._skill_directory_state(out, current, state, abandoned=abandoned)
        self.assertEqual([record["path"] for record in abandoned], [backend.AGY_LEGACY_SKILLS + "demo"])
        _, _, _, planned, _, manifest_needs = backend._plan(out, current, state)
        self.assertTrue(manifest_needs)
        self.assertEqual(planned, abandoned)
        self.assertTrue(root.exists())
        self.assertTrue(backend._apply_reconcile(out, current, state))
        self.assertFalse(root.exists())
        self.assertTrue(root.parent.is_dir())
        self.assertNotIn("skill_directories", json.loads((out / backend.MANIFEST).read_text()))
        state = backend._validate_reconcile(out, current, backend._read_manifest(out, config), config)
        self.assertFalse(backend._apply_reconcile(out, current, state))
        self.assertEqual((out / backend.AGY_SKILLS / "demo/SKILL.md").read_bytes(), b"current")

    def test_abandoned_legacy_agy_tree_with_foreign_contents_is_kept(self):
        out, root, current, config = self.legacy_agy_fixture()
        foreign = root / "references" / "notes.md"
        foreign.write_text("mine")
        manifest = (out / backend.MANIFEST).read_bytes()
        state = backend._read_manifest(out, config)
        with self.assertRaisesRegex(backend.BackendError, "unowned contents"):
            backend._apply_reconcile(out, current, state)
        self.assertEqual(foreign.read_text(), "mine")
        self.assertEqual((out / backend.MANIFEST).read_bytes(), manifest)

    def test_rebaseline_missing_manifest_adopts_recreates_and_dry_run_is_readonly(self):
        self.assertTrue(self.apply())
        out = self.root / "out"
        manifest = out / backend.MANIFEST
        manifest.unlink()
        (out / backend.LOCK).unlink()
        (out / ".claude/rules/a.md").unlink()
        agents = out / "AGENTS.md"
        agents_mtime = agents.stat().st_mtime_ns

        before = self.snapshot()
        dry = backend.rebaseline(self.config, str(RULESYNC), dry_run=True)
        self.assertEqual(before, self.snapshot())
        self.assertFalse(manifest.exists())
        self.assertFalse((out / backend.LOCK).exists())
        self.assertEqual(dry["recreated"], [".claude/rules/a.md"])
        self.assertIn("AGENTS.md", dry["adopted"])
        self.assertEqual(dry["updated"], [])
        self.assertEqual(dry["deleted"], [])
        self.assertEqual(dry["pruned_missing"], [])
        self.assertTrue(dry["manifest"])

        applied = backend.rebaseline(self.config, str(RULESYNC), dry_run=False)
        self.assertEqual(applied, dry)
        self.assertEqual(agents.stat().st_mtime_ns, agents_mtime)
        self.assertTrue((out / ".claude/rules/a.md").is_file())
        self.assertTrue(manifest.is_file())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        self.assertFalse(self.apply())
        self.assertEqual(
            backend.rebaseline(self.config, str(RULESYNC)),
            {"adopted": [], "recreated": [], "updated": [], "deleted": [], "pruned_missing": [], "manifest": False},
        )

    def test_rebaseline_updates_deletes_prunes_and_normalizes_skill_directories(self):
        self.skill("keep-retired", "Keep retired")
        self.skill("drop-retired", "Drop retired")
        self.skill("stale-skill", "Stale skill")
        self.assertTrue(self.apply())
        out = self.root / "out"
        manifest = out / backend.MANIFEST

        # Retire keep-retired and drop-retired so both enter skill_directories.
        shutil.rmtree(self.src / "skills/keep-retired")
        shutil.rmtree(self.src / "skills/drop-retired")
        self.assertTrue(self.apply())
        # Inject legacy device/inode/mode fields to verify normalization.
        self.add_legacy_identities(out, device_delta=2, inode_delta=7)
        # Remove drop-retired directories from disk (absent -> dropped on rebaseline).
        for prefix in (".agents", ".claude", ".grok"):
            shutil.rmtree(out / prefix / "skills/drop-retired")

        # Update rule a, remove stale-skill from source (leaving some files on disk and deleting others),
        # and delete one desired file that is still listed in the existing manifest.
        self.rule("a", "Rebased")
        shutil.rmtree(self.src / "skills/stale-skill")
        (out / ".agents/skills/stale-skill/reference.md").unlink()
        (out / ".claude/skills/demo/reference.md").unlink()

        before = self.snapshot()
        dry = backend.rebaseline(self.config, str(RULESYNC), dry_run=True)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(dry["recreated"], [".claude/skills/demo/reference.md"])
        self.assertEqual(dry["pruned_missing"], [".agents/skills/stale-skill/reference.md"])
        self.assertEqual(dry["updated"], [".claude/rules/a.md", ".grok/rules/a.md", "AGENTS.md"])
        self.assertIn(".agents/skills/stale-skill/SKILL.md", dry["deleted"])
        self.assertNotIn(".agents/skills/stale-skill/reference.md", dry["deleted"])
        self.assertTrue(dry["manifest"])

        applied = backend.rebaseline(self.config, str(RULESYNC), dry_run=False)
        self.assertEqual(applied, dry)
        self.assertIn("Rebased", (out / "AGENTS.md").read_text())
        self.assertTrue((out / ".claude/skills/demo/reference.md").is_file())
        self.assertFalse((out / ".agents/skills/stale-skill/SKILL.md").exists())
        saved = json.loads(manifest.read_text())
        recorded_roots = {record["path"] for record in saved["skill_directories"]}
        self.assertTrue({".agents/skills/keep-retired", ".claude/skills/keep-retired", ".grok/skills/keep-retired"} <= recorded_roots)
        self.assertFalse(any("drop-retired" in root for root in recorded_roots))
        for record in saved["skill_directories"]:
            for entry in record["directories"]:
                self.assertEqual(set(entry), {"path"})
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        self.assertFalse(self.apply())

    def test_rebaseline_refuses_conflicts_links_and_unowned_skill_files_without_mutation(self):
        self.assertTrue(self.apply())
        out = self.root / "out"
        manifest = out / backend.MANIFEST
        agents = out / "AGENTS.md"
        original_agents = agents.read_bytes()

        # 1. Externally edited file matching neither desired nor existing.
        agents.write_text("user handwritten edit\n")
        before = self.snapshot()
        for dry_run in (True, False):
            with self.subTest(case="edited-file", dry_run=dry_run):
                with self.assertRaisesRegex(backend.BackendError, "AGENTS.md"):
                    backend.rebaseline(self.config, str(RULESYNC), dry_run=dry_run)
                self.assertEqual(before, self.snapshot())
        agents.write_bytes(original_agents)

        # 2. Extra unowned file inside a desired skill directory.
        extra = out / ".agents/skills/demo/extra.txt"
        extra.write_text("mine\n")
        before = self.snapshot()
        for dry_run in (True, False):
            with self.subTest(case="unowned-skill-file", dry_run=dry_run):
                with self.assertRaisesRegex(backend.BackendError, r"\.agents/skills/demo/extra\.txt"):
                    backend.rebaseline(self.config, str(RULESYNC), dry_run=dry_run)
                self.assertEqual(before, self.snapshot())
        extra.unlink()

        # 3. Missing manifest + conflicting bytes on disk.
        saved_manifest = manifest.read_bytes()
        manifest.unlink()
        agents.write_text("diverged without manifest\n")
        before = self.snapshot()
        for dry_run in (True, False):
            with self.subTest(case="missing-manifest-conflict", dry_run=dry_run):
                with self.assertRaisesRegex(backend.BackendError, "AGENTS.md"):
                    backend.rebaseline(self.config, str(RULESYNC), dry_run=dry_run)
                self.assertEqual(before, self.snapshot())
        agents.write_bytes(original_agents)
        manifest.write_bytes(saved_manifest)

        # 4. Symlink or junction inside a desired skill directory.
        target = self.root / "link-target"
        target.mkdir()
        link = out / ".agents/skills/demo/linked"
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
        else:
            link.symlink_to(target, target_is_directory=True)
        for dry_run in (True, False):
            with self.subTest(case="skill-link", dry_run=dry_run):
                with self.assertRaisesRegex(backend.BackendError, "symlink or junction"):
                    backend.rebaseline(self.config, str(RULESYNC), dry_run=dry_run)
        os.rmdir(link) if os.name == "nt" else link.unlink()

        # 5. Pending transaction journal: dry_run refuses; live rebaseline recovers cleanly.
        mode = agents.stat().st_mode & 0o777
        (out / backend.JOURNAL).write_bytes(
            backend._journal_bytes({agents: (original_agents, mode)}, {agents: (b"after", mode)}, out, [])
        )
        agents.write_bytes(b"after")
        before = self.snapshot()
        with self.assertRaisesRegex(backend.BackendError, "pending Rulesync transaction"):
            backend.rebaseline(self.config, str(RULESYNC), dry_run=True)
        self.assertEqual(before, self.snapshot())
        result = backend.rebaseline(self.config, str(RULESYNC), dry_run=False)
        self.assertFalse((out / backend.JOURNAL).exists())
        self.assertEqual(agents.read_bytes(), original_agents)
        self.assertEqual(result, {"adopted": [], "recreated": [], "updated": [], "deleted": [], "pruned_missing": [], "manifest": False})
        self.assertTrue(backend.check(self.config, str(RULESYNC)))

    @unittest.skipIf(os.name == "nt", "POSIX mode bits")
    def test_rebaseline_adopts_group_writable_mode_and_refuses_exec_mismatch(self):
        self.assertTrue(self.apply())
        out = self.root / "out"
        (out / backend.MANIFEST).unlink()
        agents = out / "AGENTS.md"
        agents.chmod(0o664)
        result = backend.rebaseline(self.config, str(RULESYNC))
        self.assertIn("AGENTS.md", result["adopted"])
        self.assertEqual(agents.stat().st_mode & 0o777, 0o644)
        self.assertTrue(backend.check(self.config, str(RULESYNC)))

        (out / backend.MANIFEST).unlink()
        agents.chmod(0o755)
        with self.assertRaisesRegex(backend.BackendError, "AGENTS.md"):
            backend.rebaseline(self.config, str(RULESYNC))
        self.assertEqual(agents.stat().st_mode & 0o777, 0o755)


def launches(kind):
    calls = []
    real = subprocess.run
    def counted(argv, *args, **kwargs):
        if kind in argv:
            calls.append(list(argv))
        return real(argv, *args, **kwargs)
    return calls, patch.object(backend.subprocess, "run", side_effect=counted)


class NpmVersionTest(unittest.TestCase):
    """The npm install's version is read from the entry `_tool_command` runs."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.modules = self.root / "node_modules"
        package = RULESYNC.parent.parent / "rulesync"
        self.entry = self.modules / "rulesync/dist/cli/index.js"
        self.entry.parent.mkdir(parents=True)
        shutil.copy2(package / "dist/cli/index.js", self.entry)
        shutil.copyfile(package / "package.json", self.modules / "rulesync/package.json")
        (self.modules / ".bin").mkdir()
        self.shim = self.modules / ".bin" / RULESYNC.name
        if os.name == "nt":
            shutil.copyfile(RULESYNC, self.shim)
        else:
            self.shim.symlink_to("../rulesync/dist/cli/index.js")

    def tearDown(self):
        self.temp.cleanup()

    def resolve(self):
        return backend._resolve_executable({}, str(self.shim))

    def refused(self, pattern):
        with self.assertRaisesRegex(backend.BackendError, pattern):
            self.resolve()

    def replace(self, path, old, new):
        data = path.read_bytes()
        self.assertIn(old, data)
        path.write_bytes(data.replace(old, new))

    def test_pinned_and_copied_npm_installs_resolve_without_launching(self):
        with patch.object(backend.subprocess, "run", side_effect=AssertionError("launched")):
            self.assertEqual(backend._resolve_executable({}, str(RULESYNC)), str(RULESYNC))
            self.assertEqual(self.resolve(), str(self.shim))
            self.assertEqual(self.resolve(), str(self.shim))

    def test_every_call_rereads_the_version(self):
        self.assertEqual(self.resolve(), str(self.shim))
        self.replace(self.entry, b'const getVersion = () => "54.0.0";', b'const getVersion = () => "54.0.1";')
        self.refused("must be exactly 54.0.0")

    def test_wrong_missing_or_ambiguous_version_is_refused(self):
        original = self.entry.read_bytes()
        constant = b'const getVersion = () => "54.0.0";'
        for case, data, pattern in (
                ("other constant", original.replace(constant, b'const getVersion = () => "54.1.0";'), "must be exactly"),
                ("no constant", original.replace(constant, b'const getVersion = () => readVersion();'), "cannot confirm"),
                ("two constants", original.replace(constant, constant + b"\n" + constant), "cannot confirm"),
                ("other flag", original.replace(b'"-v, --version"', b'"-V, --print-version"'), "cannot confirm"),
                ("other launcher", original.replace(b"#!/usr/bin/env node", b"#!/usr/bin/env deno", 1), "cannot confirm"),
                ("CRLF entry", original.replace(b"\n", b"\r\n"), "cannot confirm")):
            with self.subTest(case=case):
                self.entry.write_bytes(data)
                self.refused(pattern)
        self.entry.write_bytes(original)
        package = self.modules / "rulesync/package.json"
        self.replace(package, b'"version": "54.0.0"', b'"version": "54.0.1"')
        self.refused("must be exactly")
        self.replace(package, b'"name": "rulesync"', b'"name": "other"')
        self.refused("cannot confirm")
        package.unlink()
        self.refused("cannot read")

    def test_missing_entry_is_not_a_placement(self):
        self.entry.unlink()
        self.refused("npm-installed Rulesync shim" if os.name == "nt" else "not found")

    @unittest.skipUnless(os.name == "nt", "npm writes a .cmd shim only on Windows")
    def test_shim_that_launches_something_else_is_refused(self):
        self.replace(self.shim, b'"%dp0%\\..\\rulesync\\dist\\cli\\index.js"', b'"%dp0%\\..\\other\\index.js"')
        self.refused("does not launch its sibling package entry")

    def test_entry_reached_through_a_link_asks_the_cli(self):
        outside = self.root / "outside"
        shutil.move(self.modules / "rulesync", outside)
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(self.modules / "rulesync"), str(outside)], check=True, capture_output=True)
        else:
            (self.modules / "rulesync").symlink_to(outside, target_is_directory=True)
        for answer, pattern in (("54.0.0", None), ("54.0.1", "must be exactly 54.0.0, not '54.0.1'")):
            answered = subprocess.CompletedProcess([], 0, answer + "\n", "")
            with self.subTest(answer=answer), patch.object(backend.subprocess, "run", return_value=answered) as run:
                if pattern:
                    self.refused(pattern)
                else:
                    self.assertEqual(self.resolve(), str(self.shim))
                self.assertIn("--version", run.call_args.args[0])

    def test_absent_bundle_runs_the_entry_and_a_different_one_is_refused(self):
        self.assertEqual(backend._tool_command(str(self.shim), ["--version"])[1], str(self.entry))
        bundle = self.root.joinpath(*backend.BUNDLE)
        bundle.parent.mkdir()
        bundle.write_text("console.log('54.0.0');\n")
        with self.assertRaisesRegex(backend.BackendError, "bundle does not match this adapter"):
            backend._tool_command(str(self.shim), ["--version"])
        if os.name != "nt":
            real = RULESYNC.parent.parent.parent.joinpath(*backend.BUNDLE)
            bundle.unlink()
            bundle.symlink_to(real)
            with self.assertRaisesRegex(backend.BackendError, "bundle does not match this adapter"):
                backend._tool_command(str(self.shim), ["--version"])

    def test_node_absent_fails_generation_with_its_cause(self):
        source = self.root / "src"
        (source / "rules").mkdir(parents=True)
        (source / "rules/a.md").write_text("---\ndescription: a\n---\n# A\n")
        config = self.root / "config.json"
        config.write_text(json.dumps({"version": 1, "input_roots": ["src"], "targets": ["codexcli"], "output_root": "out",
                                      "global": False, "features": ["rules"]}))
        empty = self.root / "no-node"
        empty.mkdir()
        with patch.dict(os.environ, {"PATH": str(empty)}), patch.object(backend.shutil, "which", return_value=None):
            with self.assertRaisesRegex(backend.BackendError, "cannot run Rulesync for codexcli|exit 127"):
                backend.apply(config, str(self.shim))
        self.assertFalse((self.root / "out/AGENTS.md").exists())


class NativeVersionTest(unittest.TestCase):
    """An executable npm did not install still answers `--version` itself."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.native = Path(self.temp.name) / ("rulesync.bat" if os.name == "nt" else "rulesync")

    def tearDown(self):
        self.temp.cleanup()

    def native_script(self, output, code):
        if os.name == "nt":
            self.native.write_text(f"@echo {output}\r\n@exit /b {code}\r\n")
        else:
            self.native.write_text(f"#!/bin/sh\necho {output}\nexit {code}\n")
            self.native.chmod(0o755)

    def test_version_answer_and_launch_failure_are_reported_distinctly(self):
        self.native_script("54.0.0", 0)
        calls, counting = launches("--version")
        with counting:
            self.assertEqual(backend._resolve_executable({}, str(self.native)), str(self.native))
        self.assertEqual(len(calls), 1)
        self.native_script("54.0.1", 0)
        with self.assertRaisesRegex(backend.BackendError, "must be exactly 54.0.0, not '54.0.1'"):
            backend._resolve_executable({}, str(self.native))
        self.native_script("env: node: No such file or directory 1>&2" if os.name == "nt" else "'env: node: No such file or directory' >&2", 127)
        with self.assertRaises(backend.BackendError) as caught:
            backend._resolve_executable({}, str(self.native))
        self.assertIn("exited 127", str(caught.exception))
        self.assertIn("env: node: No such file or directory", str(caught.exception))
        self.assertNotIn("must be exactly", str(caught.exception))
        with patch.object(backend.subprocess, "run", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(backend.BackendError, "cannot run .* --version: denied"):
                backend._resolve_executable({}, str(self.native))


class GenerationBatchTest(unittest.TestCase):
    """One `rulesync generate` covers only targets that cannot write the same path."""

    ALL = ["codexcli", "claudecode", "grokcli", "opencode", "cursor", "antigravity-cli"]
    AGENTS_MD = {"codexcli", "grokcli", "opencode", "antigravity-cli"}

    setUp, tearDown, write_config, rule, skill = (RulesyncBackendTest.setUp, RulesyncBackendTest.tearDown,
                                                  RulesyncBackendTest.write_config, RulesyncBackendTest.rule,
                                                  RulesyncBackendTest.skill)

    def load(self, targets, global_mode, features=("rules", "skills")):
        self.config.write_text(json.dumps({"version": 1, "input_roots": ["src"], "targets": targets, "output_root": "out",
                                           "global": global_mode, "features": list(features)}))
        return backend._load_config(self.config)

    def test_project_targets_sharing_agents_md_never_share_a_run(self):
        batches = backend._generation_batches(self.load(self.ALL, False))
        self.assertEqual(batches, [(["rules", "skills"], ["codexcli", "claudecode", "cursor"]), (["rules", "skills"], ["grokcli"]),
                                   (["rules", "skills"], ["opencode"]), (["rules", "skills"], ["antigravity-cli"])])
        for _, members in batches:
            self.assertLessEqual(len(self.AGENTS_MD & set(members)), 1, members)
        self.assertEqual(backend._generation_batches(self.load(["grokcli", "cursor", "codexcli"], False)),
                         [(["rules", "skills"], ["grokcli", "cursor"]), (["rules", "skills"], ["codexcli"])])

    def test_global_runs_split_only_by_features(self):
        self.assertEqual(backend._generation_batches(self.load(self.ALL, True)),
                         [(["rules", "skills"], ["codexcli", "claudecode", "grokcli", "opencode", "cursor"]),
                          (["skills"], ["antigravity-cli"])])
        self.assertEqual(backend._generation_batches(self.load(["antigravity-cli"], True, ["rules"])), [])

    def test_overlap_covers_files_prefixes_and_nesting(self):
        overlap = backend._namespaces_overlap
        self.assertTrue(overlap((("AGENTS.md",), ()), (("AGENTS.md",), ())))
        self.assertTrue(overlap(((".gemini/GEMINI.md",), ()), ((), (".gemini/",))))
        self.assertTrue(overlap(((), (".agents/",)), ((), (".agents/skills/",))))
        self.assertFalse(overlap((("CLAUDE.md",), (".claude/rules/",)), (("AGENTS.md",), (".agents/skills/",))))
        self.assertFalse(overlap(((), (".claude/",)), ((), (".claude-other/",))))

    def generated(self, targets, global_mode, per_target):
        config = self.load(targets, global_mode)
        batches = backend._generation_batches(config)
        if per_target:
            batches = [(features, [target]) for features, members in batches for target in members]
        calls, counting = launches("generate")
        with counting, patch.object(backend, "_generation_batches", return_value=batches):
            files = backend._generate(config, str(RULESYNC))
        return files, len(calls)

    def test_batched_generation_equals_per_target_generation(self):
        # Non-root rules make opencode emit unsupported settings and a root Claude
        # rule is refused beside Grok, so each kind goes only where it is placed.
        (self.src / "rules/a.md").write_text('---\ndescription: a\nroot: true\ntargets: ["codexcli", "grokcli", "opencode", "antigravity-cli", "cursor"]\n---\n# Root\n')
        (self.src / "rules/b.md").write_text('---\ndescription: b\ntargets: ["claudecode", "cursor"]\n---\n# Restricted\n')
        self.skill("licensed", "Licensed")
        skill = self.src / "skills/licensed/SKILL.md"
        skill.write_text(skill.read_text().replace("description: Licensed\n", "description: Licensed\nlicense: MIT\n"))
        for global_mode, targets, runs in ((False, ["codexcli", "claudecode", "cursor"], 1),
                                           (False, self.ALL, 4), (True, self.ALL, 2)):
            with self.subTest(global_mode=global_mode, targets=targets):
                batched, batched_runs = self.generated(targets, global_mode, False)
                separate, separate_runs = self.generated(targets, global_mode, True)
                self.assertEqual((batched_runs, separate_runs), (runs, len(targets)))
                self.assertEqual(sorted(batched), sorted(separate))
                self.assertEqual(batched, separate)
                for target in targets:
                    self.assertTrue(any(backend._allowed(target, rel, global_mode) for rel in batched), target)

    def test_a_run_sharing_a_path_fails_closed(self):
        (self.src / "rules/a.md").write_text("---\ndescription: a\nroot: true\n---\n# Shared\n")
        config = self.load(["codexcli", "grokcli"], False)
        with patch.object(backend, "_generation_batches", return_value=[(["rules", "skills"], ["codexcli", "grokcli"])]):
            with self.assertRaisesRegex(backend.BackendError, "cannot attribute AGENTS.md among codexcli,grokcli"):
                backend._generate(config, str(RULESYNC))

    def test_conflict_between_runs_is_still_explicit(self):
        (self.src / "rules/a.md").write_text("---\ndescription: a\nroot: true\ntargets: [codexcli]\n---\n# Codex\n")
        (self.src / "rules/g.md").write_text("---\ndescription: g\nroot: true\ntargets: [grokcli]\n---\n# Grok\n")
        config = self.load(["codexcli", "cursor", "grokcli"], False)
        self.assertEqual([members for _, members in backend._generation_batches(config)], [["codexcli", "cursor"], ["grokcli"]])
        with self.assertRaisesRegex(backend.BackendError, "shared-output conflict for AGENTS.md"):
            backend._generate(config, str(RULESYNC))

    def test_the_pinned_bundle_runs_and_generates_what_the_entry_does(self):
        bundle = RULESYNC.parent.parent.parent.joinpath(*backend.BUNDLE)
        self.assertTrue(bundle.is_file(), f"run npm run bundle beside {RULESYNC.parent.parent}")
        command = backend._tool_command(str(RULESYNC), ["--version"])
        self.assertEqual(command[1], str(bundle))
        self.assertEqual(subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip(), backend.VERSION)
        (self.src / "rules/a.md").write_text('---\ndescription: a\nroot: true\ntargets: ["codexcli", "grokcli", "opencode", "antigravity-cli", "cursor"]\n---\n# Root\n')
        (self.src / "rules/b.md").write_text('---\ndescription: b\ntargets: ["claudecode", "cursor"]\n---\n# Restricted\n')
        self.skill("licensed", "Licensed")
        for global_mode in (False, True):
            with self.subTest(global_mode=global_mode):
                config = self.load(self.ALL, global_mode)
                calls, counting = launches(str(bundle))
                with counting:
                    bundled = backend._generate(config, str(RULESYNC))
                self.assertEqual(len(calls), len(backend._generation_batches(config)))
                with patch.object(backend, "_rulesync_script", side_effect=lambda entry: entry):
                    self.assertEqual(backend._generate(config, str(RULESYNC)), bundled)

    def test_skill_frontmatter_is_checked_once_per_batch(self):
        (self.src / "rules/a.md").write_text('---\ndescription: a\nroot: true\ntargets: ["codexcli", "grokcli", "opencode", "antigravity-cli", "cursor"]\n---\n# Root\n')
        (self.src / "rules/b.md").write_text('---\ndescription: b\ntargets: ["claudecode", "cursor"]\n---\n# Restricted\n')
        self.skill("licensed", "Licensed")
        skill = self.src / "skills/licensed/SKILL.md"
        skill.write_text(skill.read_text().replace("description: Licensed\n", "description: Licensed\nlicense: MIT\n"))
        helper = str(Path(backend.__file__).with_name("skill_frontmatter.cjs"))
        for global_mode in (False, True):
            with self.subTest(global_mode=global_mode):
                config = self.load(self.ALL, global_mode)
                calls, counting = launches(helper)
                with counting:
                    files = backend._generate(config, str(RULESYNC))
                self.assertEqual(len(calls), len(backend._generation_batches(config)))
                licensed = [rel for rel in files if rel.endswith("licensed/SKILL.md")]
                self.assertTrue(licensed)
                for rel in licensed:
                    self.assertIn(b"license: MIT", files[rel][0], rel)

    def test_runs_overlap_and_the_first_failing_batch_is_reported(self):
        config = self.load(self.ALL, False)
        labels = [",".join(members) for _, members in backend._generation_batches(config)]
        last_done = threading.Event()
        real = subprocess.run
        def failing(argv, *args, **kwargs):
            if "generate" not in argv:
                return real(argv, *args, **kwargs)
            label = argv[argv.index("--targets") + 1]
            if label == labels[0]:
                overlapped = last_done.wait(60)
                return subprocess.CompletedProcess(argv, 3, "", "first" if overlapped else "ran alone")
            if label == labels[-1]:
                last_done.set()
            return subprocess.CompletedProcess(argv, 4, "", "later")
        with patch.object(backend.subprocess, "run", side_effect=failing):
            with self.assertRaises(backend.BackendError) as caught:
                backend._generate(config, str(RULESYNC))
        self.assertEqual(str(caught.exception), f"Rulesync generation failed for {labels[0]} (exit 3): first")


def git(repo, *args):
    run = subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
                          "-c", "commit.gpgsign=false", "-C", str(repo), *args], capture_output=True, text=True)
    return run


class GitSourceTest(unittest.TestCase):
    setUp, tearDown, write_config, rule, skill = (RulesyncBackendTest.setUp, RulesyncBackendTest.tearDown,
                                                  RulesyncBackendTest.write_config, RulesyncBackendTest.rule,
                                                  RulesyncBackendTest.skill)

    def commit(self, repo, message="accepted"):
        for args in (("init", "-q"), ("add", "-A"), ("commit", "-qm", message)):
            if args[0] != "init" or not (repo / ".git").exists():
                self.assertEqual(git(repo, *args).returncode, 0)
        return git(repo, "rev-parse", "HEAD").stdout.strip()

    def output(self):
        return {path: (path.read_bytes(), path.stat().st_mtime_ns)
                for path in (self.root / "out").rglob("*") if path.is_file()}

    def refused(self, *expected):
        before = self.output()
        for operation in (backend.preview, backend.apply, backend.check):
            # Refusal precedes generation, so skip the per-call version probe.
            with (self.subTest(operation=operation.__name__), self.assertRaises(backend.BackendError) as caught,
                  patch.object(backend, "_resolve_executable", return_value=str(RULESYNC))):
                operation(self.config, str(RULESYNC))
            for text in expected:
                self.assertIn(text, str(caught.exception))
        self.assertEqual(before, self.output())

    def test_uncommitted_git_sources_are_refused_and_export_roots_are_unchanged(self):
        (self.root / ".gitignore").write_text("*.local\n")
        (self.root / "README.md").write_text("outside the selected root\n")
        other = Path(self.temp.name) / "other ルール"
        (other / "rules").mkdir(parents=True)
        (other / "rules/b.md").write_text("---\ndescription: b\n---\n# From other checkout\n")
        other_base = self.commit(other)
        export = Path(self.temp.name) / "export"
        (export / "rules").mkdir(parents=True)
        (export / "rules/c.md").write_text("---\ndescription: c\n---\n# From export\n")
        self.write_config(["src", str(export), str(other)])
        self.config.write_text(self.config.read_text().replace('"codexcli", "claudecode", "grokcli"', '"codexcli"'))
        base = self.commit(self.root)
        self.assertTrue(backend.preview(self.config, str(RULESYNC))["changes"])
        self.assertTrue(backend.apply(self.config, str(RULESYNC)))
        self.assertTrue(backend.check(self.config, str(RULESYNC)))
        agents = (self.root / "out/AGENTS.md").read_text()
        for text in ("Hello", "From other checkout", "From export"):
            self.assertIn(text, agents)

        (self.root / "README.md").write_text("unrelated dirty file\n")
        (self.root / "notes.txt").write_text("untracked outside the selected root\n")
        (export / "rules/c.md").write_text("---\ndescription: c\n---\n# Export edit\n")
        self.assertTrue(backend.apply(self.config, str(RULESYNC)))
        self.assertIn("Export edit", (self.root / "out/AGENTS.md").read_text())

        rule = self.src / "rules/a.md"
        def edit():
            rule.write_text("---\ndescription: a\n---\n# UNACCEPTED\n")
        def conflict():
            git(self.root, "checkout", "-q", "-b", "side")
            edit()
            git(self.root, "commit", "-qam", "side")
            git(self.root, "checkout", "-q", "-")
            rule.write_text("---\ndescription: a\n---\n# Other\n")
            git(self.root, "commit", "-qam", "main")
            self.assertNotEqual(git(self.root, "merge", "-q", "side").returncode, 0)
        cases = (
            ("staged", lambda: (edit(), git(self.root, "add", "src")), "staged src/rules/a.md"),
            ("unstaged", edit, "unstaged src/rules/a.md"),
            ("both", lambda: (edit(), git(self.root, "add", "src"), rule.write_text("again\n")), "staged+unstaged src/rules/a.md"),
            ("untracked", lambda: (self.src / "rules/new ルール.md").write_text("new\n"), "untracked src/rules/new ルール.md"),
            ("ignored", lambda: (self.src / "rules/secret.local").write_text("x\n"), "ignored src/rules/secret.local"),
            ("deleted", lambda: (self.src / "skills/demo/reference.md").unlink(), "deleted src/skills/demo/reference.md"),
            ("renamed", lambda: git(self.root, "mv", "src/rules/a.md", "src/rules/z.md"), "renamed from src/rules/a.md"),
            ("nested", lambda: (git(self.src / "skills", "init", "-q", "nested"),
                                (self.src / "skills/nested/SKILL.md").write_text("nested\n")), "untracked src/skills/nested/"),
            ("unmerged", conflict, "unmerged src/rules/a.md"),
            ("other checkout", lambda: (other / "rules/b.md").write_text("changed\n"), "unstaged rules/b.md"),
            ("hidden deletion", lambda: (git(self.root, "update-index", "--skip-worktree", "src/rules/a.md"), rule.unlink()),
             "differs from commit"),
        )
        for name, mutate, expected in cases:
            with self.subTest(case=name):
                mutate()
                self.refused(expected, "commit and integrate")
                git(self.root, "merge", "--abort")
                git(self.root, "update-index", "--no-skip-worktree", "src/rules/a.md")
                for repo, head in ((self.root, base), (other, other_base)):
                    self.assertEqual(git(repo, "reset", "-q", "--hard", head).returncode, 0)
                    self.assertEqual(git(repo, "clean", "-ffdxq", "--", ".").returncode if repo == other else
                                     git(repo, "clean", "-ffdxq", "--", "src").returncode, 0)
                    self.assertEqual(git(repo, "status", "--porcelain", "--ignored", "--", "src" if repo == self.root else ".").stdout, "")

        rule.write_text("---\ndescription: a\n---\n# Accepted later\n")
        self.commit(self.root)
        self.assertTrue(backend.apply(self.config, str(RULESYNC)))
        self.assertIn("Accepted later", (self.root / "out/AGENTS.md").read_text())
        self.assertTrue(backend.check(self.config, str(RULESYNC)))

    def test_edit_during_generation_is_not_distributed_and_git_failure_fails_closed(self):
        self.write_config()
        self.config.write_text(self.config.read_text().replace('"codexcli", "claudecode", "grokcli"', '"codexcli"'))
        self.commit(self.root)
        real = backend._git
        def edit_before_archive(top, *args):
            if args[0] == "archive":
                self.rule("a", "UNACCEPTED")
            return real(top, *args)
        with patch.object(backend, "_git", side_effect=edit_before_archive):
            self.assertTrue(backend.apply(self.config, str(RULESYNC)))
        agents = (self.root / "out/AGENTS.md").read_text()
        self.assertIn("Hello", agents)
        self.assertNotIn("UNACCEPTED", agents)
        with self.assertRaises(backend.BackendError) as caught:
            backend.check(self.config, str(RULESYNC))
        self.assertIn("unstaged src/rules/a.md", str(caught.exception))

        (self.root / ".git").rename(self.root / "moved-git")
        (self.root / ".git").write_text("gitdir: missing\n")
        self.refused("git status failed")


if __name__ == "__main__":
    unittest.main()
