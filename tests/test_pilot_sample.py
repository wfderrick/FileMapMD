from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from pilot_sample import create_sample


class PilotSampleTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "sample"

    @staticmethod
    def files(root):
        return [path for path in root.rglob("*") if path.is_file()]

    def test_default_mix_and_duplicate_names(self):
        updates = []
        self.assertEqual(create_sample(self.root, progress=updates.append), self.root)
        files = self.files(self.root)
        self.assertEqual(len(files), 1000)
        self.assertEqual(updates, list(range(100, 1001, 100)))
        self.assertEqual(Counter(path.suffix for path in files), {
            ".dwg": 400, ".pdf": 400, ".csv": 40, ".xml": 40,
            ".fbk": 40, ".shp": 40, ".xlsx": 40,
        })
        relative = [path.relative_to(self.root) for path in files]
        projects = {p.parts[0] for p in relative if p.name == "Existing Ground.dwg"}
        self.assertEqual(len(projects), 40)
        houses = Counter(p.suffix for p in relative if p.stem.endswith(" House Location"))
        self.assertEqual(houses, {".dwg": 40, ".pdf": 40})
        self.assertEqual(len({str(p).casefold() for p in relative}), 1000)
        self.assertGreater(len({len(p.parts) for p in relative}), 1)
        self.assertLess(max(len(str(p)) for p in relative), 80)
        self.assertTrue(all(path.stat().st_size == 0 for path in files))

    def test_partial_project_and_reproducible_timestamps(self):
        def snapshot(root):
            return {p.relative_to(root): p.stat().st_mtime_ns for p in self.files(root)}

        updates = []
        create_sample(str(self.root), 213, progress=updates.append)
        self.assertEqual(updates, [100, 200, 213])
        first = snapshot(self.root)
        self.assertEqual(len(first), 213)
        self.assertEqual(first, snapshot(create_sample(self.root.with_name("second"), 213)))

    def test_existing_root_is_left_alone(self):
        self.root.mkdir()
        sentinel = self.root / "existing.txt"
        sentinel.write_text("keep", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            create_sample(self.root, 1)
        self.assertEqual(list(self.root.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")

    def test_invalid_count_has_no_side_effects(self):
        for count in (None, True, "10", 1.5, -1, 0, 10_001):
            with self.subTest(count=count), self.assertRaises(ValueError):
                create_sample(self.root, count)
        self.assertFalse(self.root.exists())

    def test_requires_a_local_destination_with_an_existing_parent(self):
        with self.assertRaises(ValueError):
            create_sample(r"\\server\share\pilot", 1)
        with self.assertRaises(ValueError):
            create_sample(self.root / ".." / "other", 1)
        with self.assertRaises(FileNotFoundError):
            create_sample(self.root / "nested", 1)
        self.assertFalse(self.root.exists())

    def test_cancellation_before_start_and_during_creation(self):
        with self.assertRaises(InterruptedError):
            create_sample(self.root, 1, cancelled=lambda: True)
        self.assertFalse(self.root.exists())
        updates = []
        with self.assertRaises(InterruptedError):
            create_sample(self.root, 250, progress=updates.append, cancelled=lambda: bool(updates))
        self.assertEqual(updates, [100])
        self.assertEqual(len(self.files(self.root)), 100)


if __name__ == "__main__":
    unittest.main()
