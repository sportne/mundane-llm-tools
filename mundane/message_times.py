"""Keep local metadata attached to the messages retained by compaction.

Only mapping keys enter JSON model requests. The timestamp travels with
the object, even when two messages contain exactly the same text.
"""

import time


def now_ms():
    return time.time_ns() // 1_000_000


def valid_timestamp(value):
    # Older chats have no timestamps. Use the browser Date range for new ones.
    return value is None or (type(value) is int and 0 <= value <= 8_640_000_000_000_000)


def timestamp(message):
    return getattr(message, "timestamp", None)


class TimedMessage(dict):
    def __init__(self, message, timestamp, *, images=()):
        super().__init__(message)
        self.timestamp = timestamp
        self.images = images

    def copy(self):
        # The live turn pins its original user object. Copies never retain attachments.
        return type(self)(self, self.timestamp)


class CompactionSummary(TimedMessage):
    """Only the compactor and snapshot reader can mark a summary."""

    heading = "Earlier conversation summary:\n"
