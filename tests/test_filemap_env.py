import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from filemap_env import pop_setting, setting
from library import default_data_dir, open_library


class FileMapEnvTests(unittest.TestCase):
    def test_filemap_name_wins_over_legacy_sitefile_name(self):
        with patch.dict(os.environ, {"FILEMAP_DATA_DIR": "/filemap", "SITEFILE_DATA_DIR": "/sitefile"}, clear=False):
            self.assertEqual(setting("DATA_DIR"), "/filemap")
            self.assertEqual(str(default_data_dir()), "/filemap")

    def test_legacy_sitefile_name_still_works(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FILEMAP_", "SITEFILE_"))}
        env["SITEFILE_DATA_DIR"] = "/legacy"
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(setting("DATA_DIR"), "/legacy")
            self.assertEqual(str(default_data_dir()), "/legacy")

    def test_empty_postgres_setting_disables_the_adapter(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.dict(os.environ, {"FILEMAP_POSTGRES_DSN": "", "SITEFILE_POSTGRES_DSN": "service=ignored"}):
                self.assertEqual(setting("POSTGRES_DSN"), "")
                library = open_library(Path(folder))
                self.assertEqual(getattr(library, "backend", "sqlite"), "sqlite")

    def test_pop_setting_clears_both_names(self):
        env = {"FILEMAP_POSTGRES_DSN": "service=filemap", "SITEFILE_POSTGRES_DSN": "service=sitefile", "KEEP": "1"}
        self.assertEqual(pop_setting(env, "POSTGRES_DSN"), "service=filemap")
        self.assertEqual(env, {"KEEP": "1"})
