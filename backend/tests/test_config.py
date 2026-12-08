import os
import unittest
from unittest.mock import patch

from pydantic import SecretStr

from backend.core.config import Settings


class SettingsTests(unittest.TestCase):
    def test_database_url_expands_placeholders_and_encodes_credentials(self):
        variables = {
            "DB_USER": "research-agent",
            "DB_PASSWORD": "safe@pass",
            "DB_HOST": "localhost",
            "DB_PORT": "5432",
            "DB_NAME": "research_agent",
        }
        with patch.dict(os.environ, variables):
            settings = Settings(
                _env_file=None,
                database_url=SecretStr(
                    "postgresql+psycopg2://{DB_USER}:{DB_PASSWORD}"
                    "@{DB_HOST}:{DB_PORT}/{DB_NAME}"
                ),
            )

        self.assertEqual(
            settings.database_url.get_secret_value(),
            "postgresql+psycopg2://research-agent:safe%40pass"
            "@localhost:5432/research_agent",
        )


if __name__ == "__main__":
    unittest.main()
