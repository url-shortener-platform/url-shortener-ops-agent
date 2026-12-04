"""LLM 공급자 전환(OPS_LLM) 시험. 키 값은 다루지 않는다(이름만)."""
from __future__ import annotations

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("llm_profile_under_test", ROOT / "bin" / "llm_profile.py")
lp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lp)
cspec = importlib.util.spec_from_file_location("check_boundary_llm", ROOT / "bin" / "check-boundary.py")
cb = importlib.util.module_from_spec(cspec)
cspec.loader.exec_module(cb)
REPO_CONFIG = (ROOT / "hermes" / "config.yaml").read_text(encoding="utf-8")


def env_file(text: str) -> Path:
    p = Path(tempfile.mkdtemp()) / ".env"
    p.write_text(text)
    return p


class LlmProfileTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {}, clear=False)
        patcher.start()
        os.environ.pop("OPS_LLM", None)
        self.addCleanup(patcher.stop)

    def test_default_is_anthropic_and_repo_config_matches_it(self):
        self.assertEqual(lp.active(env_file("ANTHROPIC_API_KEY=x\n")), "anthropic")
        self.assertEqual(lp.render(REPO_CONFIG, "anthropic"), REPO_CONFIG, "저장소 설정은 anthropic 프로필과 같아야 함")

    def test_openai_changes_only_model_lines(self):
        self.assertEqual(lp.active(env_file("OPS_LLM=openai\nOPENAI_API_KEY=x\n")), "openai")
        out = lp.render(REPO_CONFIG, "openai")
        self.assertIn("  provider: openai-api\n", out)
        self.assertIn("  default: gpt-6.2-sol\n", out)
        diff = [(a, b) for a, b in zip(REPO_CONFIG.splitlines(), out.splitlines()) if a != b]
        self.assertEqual(len(diff), 2)
        self.assertEqual(len(REPO_CONFIG.splitlines()), len(out.splitlines()))

    def test_unknown_or_missing_block_fails_loudly(self):
        with self.assertRaises(SystemExit):
            lp.active(env_file("OPS_LLM=gemini\n"))
        with self.assertRaises(SystemExit):
            lp.render("platform_toolsets:\n  default: x\n", "openai")

    def test_nested_default_outside_model_is_untouched(self):
        text = "model:\n  provider: anthropic  # 주석\n  default: claude-sonnet-5-5\nother:\n  default: keep\n"
        out = lp.render(text, "openai")
        self.assertIn("provider: openai-api  # 주석", out)
        self.assertIn("other:\n  default: keep\n", out)

    def test_boundary_compares_with_profile_and_one_llm_key(self):
        d = Path(tempfile.mkdtemp())
        (d / "repo.yaml").write_text(REPO_CONFIG)
        (d / "data.yaml").write_text(lp.render(REPO_CONFIG, "openai"))
        self.assertTrue(cb.same_config(d / "repo.yaml", d / "data.yaml", "openai"))
        self.assertFalse(cb.same_config(d / "repo.yaml", d / "data.yaml", "anthropic"))
        insp = lambda *names: {"Config": {"Env": [f"{n}=v" for n in names]}}
        self.assertTrue(cb.judge_llm_key(insp("OPENAI_API_KEY", "SLACK_BOT_TOKEN"), "openai")[0])
        self.assertFalse(cb.judge_llm_key(insp("OPENAI_API_KEY", "ANTHROPIC_API_KEY"), "openai")[0], "예전 키가 남으면 실패")
        self.assertFalse(cb.judge_llm_key(insp("SLACK_BOT_TOKEN"), "anthropic")[0])


if __name__ == "__main__":
    unittest.main()
