"""bin/block-lab-up.py(7단계 T3): 운영 입구 검사를 lab 계정으로 옮기는 부분과 권한."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("block_lab_up", ROOT / "bin/block-lab-up.py")
B = importlib.util.module_from_spec(spec)
spec.loader.exec_module(B)


class BlockLab(unittest.TestCase):
    def test_policy_subject_moves_only_when_both_are_found(self):
        out = B.lab_policies(f'a: "{B.GROUP}"\nb: "{B.GROUP}"\n')
        self.assertEqual((out.count(B.ACT), out.count("request.userInfo.groups")), (2, 0))
        for text in ("", f'"{B.GROUP}"', f'"{B.GROUP}"' * 3):
            with self.assertRaises(SystemExit):
                B.lab_policies(text)

    def test_role_is_create_and_forty_names(self):
        rules = B.role()[0]["rules"]
        self.assertEqual([r["verbs"] for r in rules], [["create"], ["get", "delete"]])
        self.assertEqual(len(set(rules[1]["resourceNames"])), 40)
        self.assertNotIn("resourceNames", rules[0])

    def test_chart_version_must_be_pinned(self):
        self.assertEqual(B.chart_version("    targetRevision: 41.0.2\n"), "41.0.2")
        with self.assertRaises(SystemExit):
            B.chart_version("    targetRevision: '*'\n")


if __name__ == "__main__":
    unittest.main()
