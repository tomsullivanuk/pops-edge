"""Synthetic, offline release and drift acceptance cases."""
import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from tools import release_drift as drift


def inventory():
    file = {"mode": "0644", "sha256": "1" * 64}
    entry = dict(source=dict(commit="a" * 40, tree="b" * 40),
                 runtime="2" * 64,
                 files={"a.py": file, "b.py": file.copy(), "active": {"link": "a.py"}},
                 jobs={"collector": {"disk": "3" * 64, "loaded": "3" * 64}})
    legacy = dict(source={"legacy": "4" * 64}, runtime="5" * 64,
                  jobs={}, files={"reader.py": file.copy()})
    return dict(version=1, components=dict(mlb=entry, reader=legacy))


class Drift(unittest.TestCase):
    def setUp(self):
        self.expected = inventory()
        self.actual = copy.deepcopy(self.expected)
        self.entry = self.actual["components"]["mlb"]

    def findings(self):
        return drift.compare(self.expected, self.actual)

    def test_pin_is_informational_only_for_exact_source(self):
        self.assertEqual(self.findings(), [])
        self.assertEqual(drift.compare(self.expected, self.actual, "f"*40),
                         ["component[0].source.approved-pin"])
        self.entry["source"]["tree"] = "f"*40
        self.assertEqual(self.findings(), ["component[0].source.changed"])

    def test_content_mode_link_runtime(self):
        self.entry["runtime"] = "0"*64
        self.entry["files"]["a.py"].update(sha256="9"*64, mode="0755")
        self.entry["files"]["active"]["link"] = "b.py"
        self.assertEqual(self.findings(), [
            "component[0].runtime.changed", "component[0].files[0].mode.changed",
            "component[0].files[0].sha256.changed", "component[0].files[1].link.changed"])

    def test_missing_extra(self):
        files = self.entry["files"]
        files["c.py"] = files.pop("b.py")
        del self.actual["components"]["reader"]
        self.assertEqual(self.findings(), ["component[0].files[2].missing",
                                           "component[0].files[3].extra", "component[1].missing"])

    def test_reject_link_escape_chain_dangling_and_prefix(self):
        for target in ("../outside", "/absolute", "active", "gone", "a/../b.py"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.entry["files"]["active"]["link"] = target
                self.findings()
        self.entry["files"]["active"]["link"] = "a.py"
        self.entry["files"]["active/child"] = self.entry["files"]["b.py"]
        with self.assertRaises(ValueError):
            self.findings()

    def test_schedule_and_loaded_disagreement(self):
        job = self.entry["jobs"]["collector"]
        job["disk"] = "4"*64
        self.assertEqual(self.findings(), ["component[0].jobs[0].disk.changed",
                                           "component[0].jobs[0].observed.loaded-mismatch"])
        job["loaded"] = job["disk"]
        self.assertIn("component[0].jobs[0].loaded.changed", self.findings())

    def test_unknown_even_if_both_equal(self):
        self.entry["jobs"]["collector"]["loaded"] = None
        self.entry["runtime"] = None
        self.entry["files"] = None
        self.expected = copy.deepcopy(self.actual)
        self.assertEqual(self.findings(), ["component[0].runtime.unknown",
                                           "component[0].files.unknown",
                                           "component[0].jobs[0].loaded.unknown"])

    def test_untrusted_fields(self):
        for value in (True, 2, "1"):
            self.actual["version"] = value
            with self.assertRaises(ValueError):
                self.findings()
        self.actual = inventory()
        self.actual["components"] = {}
        with self.assertRaises(ValueError):
            self.findings()

    def test_inventory_file_symlink_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / "record"
            record.write_text(json.dumps(self.expected))
            alias = Path(tmp) / "alias"
            alias.symlink_to(record)
            with self.assertRaises(ValueError):
                drift.read_record(alias)

    def test_cli_read_only_redaction_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp)/"approved", Path(tmp)/"observed"
            a.write_text(json.dumps(self.expected))
            self.entry["files"]["private_name"] = self.entry["files"]["b.py"]
            for data, code in [(a.read_text(), 0), (json.dumps(self.actual), 1),
                               ('{"version":1,"version":1,"components":{}}', 2),
                               ('{"private_name":"never_print"}', 2), ("{", 2)]:
                b.write_text(data)
                before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in (a, b)]
                outputs = []
                for _ in range(2):
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(drift.main([str(a), str(b),
                                                     "--main", "c"*40]), code)
                    outputs.append(out.getvalue())
                self.assertEqual(outputs[0], outputs[1])
                self.assertNotIn("private_name", outputs[0])
                self.assertNotIn("never_print", outputs[0])
                self.assertEqual(set(Path(tmp).iterdir()), {a, b})
                self.assertEqual(before, [(p.read_bytes(), p.stat().st_mtime_ns) for p in (a, b)])
