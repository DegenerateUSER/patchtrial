"""The patch lab accepts only its bounded, reviewable handler grammar."""
import unittest

from patchtrial.sandbox import APP


BASELINE = (APP / "activation.py").read_text()
INSERT = "    db.execute(\"INSERT OR IGNORE INTO workspaces VALUES (?, ?, ?, 'active', ?)\", (f\"workspace-{activation_id}\", activation_id, customer_id, \"provisioned\"))\n"
HEADER = "def perform_activation(db, activation_id, customer_id, retry_flag):\n"
ACCEPTED = '    return 200, {"status": "accepted", "activation_id": activation_id}\n'


class HandlerTests(unittest.TestCase):
    def compile(self, source):
        from patchtrial.patch_lab_handler import compile_handler

        return compile_handler(source, BASELINE.encode())

    def test_compiles_submitted_source_not_a_builtin_candidate(self):
        base = self.compile(BASELINE)
        revised = self.compile(HEADER + INSERT + ACCEPTED)
        ineffective = self.compile(HEADER + "    if not retry_flag:\n    " + INSERT + ACCEPTED)
        self.assertNotEqual(revised, base)
        self.assertNotEqual(ineffective, revised)
        self.assertIn(b"if not retry_flag", ineffective)
        self.assertEqual(self.compile(revised.decode()), revised)

    def test_rejects_changes_outside_the_one_handler(self):
        for source in (
            "other = 1\n" + HEADER + ACCEPTED,
            HEADER + "    extra = 1\n" + ACCEPTED,
            HEADER + "    for item in ():\n        pass\n" + ACCEPTED,
            (HEADER + INSERT + ACCEPTED).replace("OR IGNORE", "OR REPLACE"),
            (HEADER + INSERT + ACCEPTED).replace("customer_id, \"provisioned\"", "activation_id, \"provisioned\""),
            HEADER + "    if retry_flag:\n    " + ACCEPTED,
            (HEADER + ACCEPTED).replace("retry_flag):", "retry_flag=False):"),
            (HEADER + ACCEPTED).replace("return 200", "return True"),
            HEADER + ACCEPTED + "    pass\n",
        ):
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.compile(source)

    def test_comments_or_module_docstring_do_not_turn_baseline_into_a_change(self):
        self.assertEqual(self.compile(BASELINE), self.compile("# reviewed syntax only\n" + BASELINE))


if __name__ == "__main__":
    unittest.main()
