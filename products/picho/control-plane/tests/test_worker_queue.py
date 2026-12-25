import unittest

from app.worker_queue import validate_transition


class PichoWorkerQueueContractTests(unittest.TestCase):
    def test_acceptance_can_enter_building(self):
        self.assertTrue(validate_transition("accepted", "building"))

    def test_acceptance_can_fail(self):
        self.assertTrue(validate_transition("accepted", "failed"))

    def test_building_can_finish_ready_or_failed(self):
        self.assertTrue(validate_transition("building", "ready"))
        self.assertTrue(validate_transition("building", "failed"))

    def test_terminal_states_cannot_transition(self):
        for status in ("ready", "failed", "cancelled"):
            self.assertFalse(validate_transition(status, "building"))
            self.assertFalse(validate_transition(status, "ready"))

    def test_skips_unsupported_transitions(self):
        self.assertFalse(validate_transition("queued", "building"))
        self.assertFalse(validate_transition("accepted", "ready"))
        self.assertFalse(validate_transition("building", "accepted"))


if __name__ == "__main__":
    unittest.main()
