"""A cancelled interaction must not affect later turns or terminal output."""

import io
import threading
import unittest
from unittest.mock import Mock, patch

from mundane import interaction
from mundane.network import Transfer
from mundane.ssh import Worker
from mundane.tools.git import WorkingTree
from mundane.ssh_transport import Channel


class InteractionTests(unittest.TestCase):
    def test_stopped_exchange_sends_nothing(self):
        original_start = threading.Thread.start
        for during_start in (False, True):
            stop = threading.Event()
            channel = Channel.__new__(Channel)
            channel.timeout = 1
            channel.process = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(b'{"result":"ok"}\n'))

            def start(thread):
                stop.set()
                original_start(thread)

            if not during_start:
                stop.set()
            with (self.subTest(during_start=during_start), interaction.using(Mock(), stop),
                  patch.object(threading.Thread, "start", start), self.assertRaises(interaction.Cancelled)):
                worker = Worker.__new__(Worker)
                worker.model = Mock(retries=0)
                worker.settings = Mock(access={"write_approval": "never"})
                worker.approve = worker.uncertain = None
                worker.channel = channel
                worker.close = Mock()
                channel.process.poll.return_value = None
                tool = Mock(writes=True)
                tool.name = "write_file"
                worker.execute(tool, {"path": "new.txt"})
            self.assertEqual(channel.process.stdin.getvalue(), b"")
            self.assertIsNone(worker.uncertain)

    def test_stopped_review_does_not_launch_another_git_command(self):
        stop = threading.Event()
        stop.set()
        tree = WorkingTree.__new__(WorkingTree)
        tree.git, tree.workspace = "git", "."
        with (interaction.using(None, stop), patch("mundane.tools.git.subprocess.run") as run,
              self.assertRaises(interaction.Cancelled)):
            tree._invoke(["rev-parse", "HEAD"])
        run.assert_not_called()

    def test_pause_before_http_worker_starts(self):
        stop = threading.Event()
        read = Mock()
        original_start = threading.Thread.start

        def start(thread):
            stop.set()
            original_start(thread)
            thread.join()

        with (interaction.using(Mock(), stop), patch.object(threading.Thread, "start", start),
              self.assertRaises(interaction.Cancelled)):
            Transfer().run(read)
        read.assert_not_called()

    def test_cancel_and_restore(self):
        output = Mock()
        stop = threading.Event()
        with patch("mundane.terminal.progress") as terminal:
            with self.assertRaises(interaction.Cancelled), interaction.using(output, stop):
                interaction.progress("working")
                stop.set()
                interaction.pause(60)
            interaction.check_cancelled()
            interaction.progress("done")
        terminal.assert_called_once_with("done")
        output.progress.assert_called_once_with("working")
