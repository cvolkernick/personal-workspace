import pathlib, unittest
HTML = (pathlib.Path(__file__).parent.parent / "index.html").read_text()
class GlanceA2(unittest.TestCase):
    def test_dark_glass_scoped(self):
        self.assertIn("Glance A2 Dark Glass", HTML)
        self.assertIn('#kpi-grid .kpi', HTML)
    def test_sparklines_real_history_only(self):
        self.assertIn("fcc-kpi-history-v1", HTML)
        self.assertIn("trend collecting", HTML)
        for sid in ["liquid-usdc","vault-usdc","card-util","ltv","nav","btc-usd"]:
            self.assertIn(sid, HTML)
if __name__ == "__main__":
    unittest.main()
