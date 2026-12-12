"""Executable graph regressions; benchmark: node tests/memory_graph_perf.cjs --benchmark."""

import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("node"), "Node is needed for the graph behavior checks")
class MemoryGraphPerformanceTests(unittest.TestCase):
    def run_case(self, name):
        result = subprocess.run(
            [shutil.which("node"), str(ROOT / "tests/memory_graph_perf.cjs"), name],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"PASS {name}", result.stdout)

    def test_consecutive_stability_final_draw_and_idle(self):
        self.run_case("settling")

    def test_data_resize_filters_reopen_and_late_callbacks(self):
        self.run_case("wake")

    def test_container_resize_wake_deduplication_and_observer_fallback(self):
        self.run_case("containerResize")

    def test_shifted_canvas_hit_coordinates(self):
        self.run_case("shiftedCanvasHitCoordinates")

    def test_drag_selection_pan_zoom_hover_and_recall(self):
        self.run_case("interaction")

    def test_persistent_index_and_linear_edge_visits(self):
        self.run_case("index")

    def test_symmetric_forces_and_dragged_node_anchor(self):
        self.run_case("forces")


if __name__ == "__main__":
    unittest.main()
