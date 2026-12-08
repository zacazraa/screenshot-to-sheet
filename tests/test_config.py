import os
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from slipbot.config import Settings


class SettingsTests(unittest.TestCase):
    def test_explicit_environment_file_overrides_ambient_mode(self):
        with TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text("LIVE_MODE=false\nMAX_QUEUE_SIZE=7\n", encoding="utf-8")
            with patch.dict(
                os.environ, {"LIVE_MODE": "true", "MAX_QUEUE_SIZE": "999"}, clear=True
            ):
                settings = Settings.load(env_file)

        self.assertFalse(settings.live_mode)
        self.assertEqual(settings.max_queue_size, 7)

    def test_runtime_refuses_expensive_model_override(self):
        with patch.dict(os.environ, {}, clear=True):
            settings = Settings.load()

        with self.assertRaisesRegex(RuntimeError, "must use gpt-5.6-luna"):
            replace(settings, fallback_model="gpt-5.6-sol").validate_runtime()


if __name__ == "__main__":
    unittest.main()
