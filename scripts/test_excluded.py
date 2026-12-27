"""Which repositories `build-realms-index.py` leaves out. No token and no network:

    python3 -m unittest discover -s scripts
"""

import importlib.util
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("build_realms_index", Path(__file__).with_name("build-realms-index.py"))
index = importlib.util.module_from_spec(spec)
spec.loader.exec_module(index)


class ExcludedTest(unittest.TestCase):
    def entry(self, name: str):
        repo = {"name": name, "full_name": f"embabel-worlds/{name}", "clone_url": "c", "html_url": "h"}
        with mock.patch.object(index, "get", return_value=None) as self.get:
            return index.entry(repo, [], set())

    def test_a_rebuild_does_not_bring_trail_native_back(self):
        self.assertIsNone(self.entry("realm-trail-native"))
        self.get.assert_not_called()

    def test_the_other_trail_realms_are_still_offered(self):
        for name in ("trail-planner", "trail-status"):
            self.assertEqual(self.entry(f"realm-{name}")["name"], name)


if __name__ == "__main__":
    unittest.main()
