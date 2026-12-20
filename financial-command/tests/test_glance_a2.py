import pathlib, unittest
HTML = (pathlib.Path(__file__).parent.parent / "index.html").read_text()
class GlanceA2(unittest.TestCase):
    def test_dark_glass_scoped(self):
        self.assertIn("Glance A2 Dark Glass", HTML)
        self.assertIn('#kpi-grid .kpi', HTML)
    def test_sparklines_real_history_only(self):
        self.assertIn("fcc-kpi-history-v1", HTML)
        self.assertIn("trend collecting", HTML)
        for sid in ["working-usdc","card-util","ltv","nav","daily-flow-net"]:
            self.assertIn(sid, HTML)
    def test_treasury_kpis_preserved(self):
        # Port onto work/treasury: live KPI set + Auto Fleet tab stay intact.
        self.assertIn('"Daily flow"', HTML)
        self.assertIn("#auto-fleet-panel", HTML)
        self.assertEqual(HTML.count("sparkHtml(k) +"), 1)
if __name__ == "__main__":
    unittest.main()
