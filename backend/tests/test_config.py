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

    def test_to_psycopg_url_preserves_unix_socket_slashes(self):
        from app.db.engine import _to_psycopg_url

        self.assertEqual(
            _to_psycopg_url("postgresql:///localdb"),
            "postgresql+psycopg:///localdb",
        )
        self.assertEqual(
            _to_psycopg_url("postgresql://u:p@ep.neon.tech/neondb"),
            "postgresql+psycopg://u:p@ep.neon.tech/neondb?sslmode=require",
        )


if __name__ == "__main__":
    unittest.main()
