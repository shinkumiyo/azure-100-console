"""Guard the raw SQL entry points used in this project. Values belong in bindings."""
import ast
from pathlib import Path
import unittest


class SqlPolicyTests(unittest.TestCase):
    def test_raw_sql_is_static(self):
        for source in (Path(__file__).resolve().parents[1] / "azure").rglob("*.py"):
            tree = ast.parse(source.read_text(encoding="utf-8"))
            for call in ast.walk(tree):
                if not isinstance(call, ast.Call):
                    continue
                name = getattr(call.func, "attr", getattr(call.func, "id", ""))
                if name not in {"execute", "executemany", "executescript", "exec_driver_sql", "text", "literal_column"}:
                    continue
                arg = call.args[0] if call.args else None
                if name == "execute" and isinstance(arg, ast.Call) and getattr(arg.func, "id", "") == "text":
                    continue  # The nested text() call is checked independently.
                self.assertTrue(isinstance(arg, ast.Constant) and isinstance(arg.value, str),
                                f"{source.name}:{call.lineno} use a static statement and bind parameters")
