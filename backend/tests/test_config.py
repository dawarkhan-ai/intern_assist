import tempfile
import unittest
from pathlib import Path

from app.core import config


class ConfigEnvTests(unittest.TestCase):
    def test_normalise_env_lines_handles_colon_before_equals(self):
        with tempfile.TemporaryDirectory() as td:
            env_file = Path(td) / ".env"
            env_file.write_text(
                "\ufeffDATABASE_URL: postgresql://u:p@h/db?sslmode=require\n"
                "JWT_SECRET_KEY: abc=123\n"
                "APP_PORT = 8000\n"
                "# comment\n",
                encoding="utf-8",
            )
            config._normalise_env_lines(env_file)
            self.assertEqual(
                env_file.read_text(encoding="utf-8"),
                "DATABASE_URL=postgresql://u:p@h/db?sslmode=require\n"
                "JWT_SECRET_KEY=abc=123\n"
                "APP_PORT=8000\n"
                "# comment\n",
            )


if __name__ == "__main__":
    unittest.main()
