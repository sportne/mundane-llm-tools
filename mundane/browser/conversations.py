"""Project a validated session into a transcript without exposing tool payloads."""

from ..diagnostics import redact
from ..history import entries
from ..message_times import timestamp


def public_turn(question, answer, *, retained=None, error=None, writes=None,
                sent_at=None, received_at=None, retained_at=None):
    """Only these fields belong in transcript pages and downloads."""
    return dict(question=question, retained=retained or [], answer=answer, error=error, writes=writes or [],
                sentAt=sent_at, receivedAt=received_at, retainedAt=retained_at or [])


def transcript(messages, session):
    """Prefer a complete recorded transcript. Otherwise show the saved context."""
    history = session.history
    if history and history.boundary:
        try:
            pairs = recorded(entries(history.path, history.boundary))
            if len(pairs) == session.turns:
                return pairs
        except (OSError, ValueError):
            # The session loader already validated the context before switching.
            pass

    pairs = []
    questions = []
    for index, message in enumerate(messages):
        if message["role"] == "user" and not message.get("name"):
            questions.append(message)
        elif message["role"] == "assistant" and not message.get("tool_calls"):
            # Delegated instructions precede a named tool result. Skip those too.
            if index + 1 < len(messages) and messages[index + 1].get("name") == "tool_result":
                continue
            # Automatic compaction can pin several verbatim instructions
            # before the summary. None of them is a question it answered.
            answer = message["content"]
            if answer.startswith("Earlier conversation summary:\n"):
                pairs.append(public_turn(None, answer, retained=[q["content"] for q in questions],
                                         retained_at=[timestamp(q) for q in questions], received_at=timestamp(message)))
            elif questions:
                question = questions[-1]
                pairs.append(public_turn(question["content"], answer, sent_at=timestamp(question),
                                         received_at=timestamp(message)))
            questions = []
    return pairs


def recorded(log):
    pairs = []
    question = None
    for entry in log:
        if entry["role"] == "user":
            question = entry
        elif entry["role"] == "assistant" and not entry.get("calls") and question is not None:
            pairs.append(public_turn(question["content"], entry["content"], sent_at=question.get("timestamp"),
                                     received_at=entry.get("timestamp")))
            question = None
    return pairs


# Keep session objects on the server. Send the sidebar a display name and an ID it can
# return on a later request. JavaScript dates use milliseconds.
def catalog(session):
    items = session.available()
    rows = [dict(id=item.id, name=redact(item.name, session.credentials), kept=item.kept,
                 turns=item.turns, updated=item.updated // 1_000_000) for item in items]
    return {item.id: item for item in items}, rows
