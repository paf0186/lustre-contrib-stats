import datetime as dt
import json
import os
import unittest

import lustre_contrib_stats as s

D = dt.date.fromisoformat
CFG = json.load(open(os.path.join(os.path.dirname(__file__), "affiliations.json")))


class Affiliation(unittest.TestCase):
    def test_domains(self):
        self.assertEqual(s.domain_org("a@whamcloud.com", CFG), "DDN")
        self.assertEqual(s.domain_org("a@us.hpe.com", CFG), "HPE")
        self.assertIsNone(s.domain_org("a@gmail.com", CFG))
        self.assertEqual(s.domain_org("a@lanl.gov", CFG), "LANL")

    def test_person_override(self):
        c = dict(name="James Simmons", email="jsimmons@infradead.org", adate="2023-01-01")
        self.assertEqual(s.commit_org(c, CFG), "ORNL")

    def test_majority_in_window(self):
        ev = [(D("2024-06-01"), "A"), (D("2024-10-01"), "B"), (D("2024-11-01"), "B"),
              (D("2025-06-01"), "C")]
        self.assertEqual(s.affiliation_at(ev, D("2024-12-31")), "B")

    def test_not_yet_and_late_first_patch(self):
        ev = [(D("2025-06-01"), "A")]
        self.assertEqual(s.affiliation_at(ev, D("2021-12-10")), s.NOTYET)
        self.assertEqual(s.affiliation_at(ev, D("2024-12-31")), "A")

    def test_recent_ignores_stale_work_address(self):
        ev = [(D("2024-01-01"), "SUSE")] * 6 + [(D("2026-07-01"), None)] * 2
        self.assertEqual(s.affiliation_recent(ev), s.INDEP)

    def test_recent_majority(self):
        ev = [(D("2026-01-01"), "DDN")] * 4 + [(D("2026-11-01"), "NVIDIA")] * 6
        self.assertEqual(s.affiliation_recent(ev), "NVIDIA")


if __name__ == "__main__":
    unittest.main()
