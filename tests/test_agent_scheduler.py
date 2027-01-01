"""Exercise real executor boundaries with synchronized, model-free workers."""

import threading
import unittest

from mundane import interaction
from mundane.agent_scheduler import INTERRUPTED, SKIPPED, run_batch
from mundane.live_input import LiveInput
from mundane.workspace import WorkspaceError


class AgentSchedulerTests(unittest.TestCase):
    def test_default_width_serializes_whole_assignments(self):
        owner = threading.current_thread()
        progress = []
        workers = set()

        def run(job, stop, report):
            workers.add(threading.current_thread())
            for phase in ("model", "translate", "retry"):
                report(phase)
            return job.upper()

        def emit(index, text):
            self.assertIs(threading.current_thread(), owner)
            progress.append((index, text))

        self.assertEqual(run_batch("abc", run, emit), ["A", "B", "C"])
        self.assertEqual(len(workers), 1)
        self.assertNotIn(owner, workers)
        self.assertFalse(workers.pop().is_alive())
        self.assertEqual(progress, [(i, step) for i in range(3) for step in ("model", "translate", "retry")])

    def test_overlap_reuses_free_slot_and_orders_outcomes(self):
        first = threading.Event()
        release = threading.Event()
        progress = []

        def run(job, stop, report):
            if job == "a":
                first.set()
                self.assertTrue(release.wait(5))
            else:
                self.assertTrue(first.wait(5))
            report(job)
            return job.upper()

        def emit(index, text):
            progress.append((index, text))
            # Only b finishing can make the slot available to c.
            if text == "c":
                release.set()

        self.assertEqual(run_batch("abc", run, emit, width=2), ["A", "B", "C"])
        self.assertEqual(progress, [(1, "b"), (2, "c"), (0, "a")])

    def test_steer_preserves_previous_answer_interrupts_active_and_skips_rest(self):
        stop = interaction.ChildStop()
        editor = LiveInput(())
        editor.start("Inspect")
        editor.open_agents(1, True, stop)
        self.assertIn("interrupts agents", editor.hint())
        self.assertLess(len(editor.hint()), 80)
        # Submit from outside the owner thread while two workers are live.
        both_started = threading.Barrier(2, action=lambda: editor.poll(iter("/steer Finish\r/unqueue\r")))

        def run(job, stop, report):
            if job == "a":
                return "finished"
            self.assertIn(job, "bc")
            both_started.wait(5)
            self.assertTrue(stop.is_set())
            if job == "b":
                raise interaction.Cancelled
            report("late progress")
            return "late answer"

        results = run_batch("abcd", run, self.fail, stop, width=2)
        self.assertEqual(results, ["finished", INTERRUPTED, INTERRUPTED, SKIPPED])
        self.assertEqual(editor.take_steer(), "Finish")

    def test_direction_before_admission(self):
        stop = interaction.ChildStop()
        stop.set()
        self.assertEqual(run_batch("ab", self.fail, self.fail, stop), [SKIPPED, SKIPPED])

    def test_stop_reaches_child_before_owner_can_poll(self):
        parent = threading.Event()
        checked = threading.Event()
        observed = []

        def run(job, stop, report):
            with interaction.using(None, stop):
                report("waiting")
                self.assertTrue(parent.wait(5))
                observed.append((stop.is_set(), stop.wait(0)))
                checked.set()
                interaction.check_cancelled()

        def emit(index, text):
            parent.set()
            self.assertTrue(checked.wait(5))

        with interaction.using(None, parent), self.assertRaises(interaction.Cancelled):
            run_batch("ab", run, emit)
        self.assertEqual(observed, [(True, True)])

    def test_stop_escapes_and_joins_worker_before_return(self):
        for cancel in ("keyboard", "parent"):
            with self.subTest(cancel=cancel):
                parent = threading.Event()
                finished = threading.Event()

                def run(job, stop, report):
                    self.assertEqual(job, "a")
                    with interaction.using(None, stop):
                        report("working")
                        try:
                            interaction.pause(5)
                        except interaction.Cancelled:
                            finished.set()
                            raise

                def emit(index, text):
                    if cancel == "keyboard":
                        raise KeyboardInterrupt
                    parent.set()

                with interaction.using(None, parent), self.assertRaises(KeyboardInterrupt):
                    run_batch("ab", run, emit)
                self.assertTrue(finished.is_set())

    def test_fatal_error_signals_sibling_and_propagates(self):
        first = threading.Event()
        stopped = threading.Event()

        def run(job, stop, report):
            if job == "a":
                first.set()
                if stop.wait(5):
                    stopped.set()
                    raise interaction.Cancelled
                self.fail("Sibling was not cancelled")
            self.assertEqual(job, "b")
            self.assertTrue(first.wait(5))
            raise WorkspaceError("workspace lost")

        with self.assertRaisesRegex(WorkspaceError, "workspace lost"):
            run_batch("abc", run, self.fail, width=2)
        self.assertTrue(stopped.is_set())

    def test_unexpected_worker_cancellation_is_not_steering(self):
        def run(job, stop, report):
            raise interaction.Cancelled

        with self.assertRaises(interaction.Cancelled):
            run_batch("a", run, self.fail)
