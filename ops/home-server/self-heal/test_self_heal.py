import unittest
from self_heal import plan, WINDOW_SECONDS

C = [{"name": "immich_server", "project": "immich"}]
D = [{"name": "sabnzbd-sabnzbd-1", "project": "sabnzbd"}]


class PlanTests(unittest.TestCase):
    def test_acts_only_after_consecutive_runs(self):
        s = {}
        for _ in range(2):
            a, s = plan(C, s, 0)
            self.assertEqual(a, [])
        a, s = plan(C, s, 0)
        self.assertEqual(a, [("unit", "immich.service")])

    def test_container_restart_for_unsupervised_project(self):
        s = {}
        for _ in range(3):
            a, s = plan(D, s, 0)
        self.assertEqual(a, [("container", "sabnzbd-sabnzbd-1")])

    def test_recovery_resets_counter(self):
        _, s = plan(C, {}, 0)
        _, s = plan([], s, 0)
        a, s = plan(C, s, 0)
        self.assertEqual(s["counts"]["immich.service"], 1)

    def test_restart_cap_per_window(self):
        s, fired = {}, 0
        for i in range(30):
            a, s = plan(C, s, i)
            fired += len(a)
        self.assertEqual(fired, 3)
        a, s = plan(C, s, WINDOW_SECONDS + 100)
        for _ in range(3):
            a, s = plan(C, s, WINDOW_SECONDS + 100)
        self.assertEqual(a, [("unit", "immich.service")])

    def test_collector_excluded(self):
        s = {}
        for _ in range(5):
            a, s = plan([{"name": "x", "project": "home-collector"}], s, 0)
            self.assertEqual(a, [])


if __name__ == "__main__":
    unittest.main()
