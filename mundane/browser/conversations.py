"""Project a validated session into a transcript without exposing tool payloads."""

from ..context import combined_question, starts_turn
from ..diagnostics import redact
from ..history import entries
from ..message_times import timestamp
from ..snapshots import delegated_request


def public_turn(question, answer, *, retained=None, error=None, writes=None,
                sent_at=None, received_at=None, retained_at=None, original_question=None, directions=None):
    """Only these fields belong in transcript pages and downloads."""
    turn = dict(question=question, retained=retained or [], answer=answer, error=error, writes=writes or [],
                sentAt=sent_at, receivedAt=received_at, retainedAt=retained_at or [])
    if directions:
        turn.update(originalQuestion=original_question, directions=directions)
    return turn


def answered(question, directions, answer, received_at):
    text = combined_question(question["content"], [item["text"] for item in directions])
    return public_turn(text, answer, sent_at=question.get("timestamp", timestamp(question)), received_at=received_at,
                       original_question=question["content"], directions=directions)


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
        if starts_turn(message):
            directions = []
            questions.append((message, directions))
        elif message.get("name") == "steer" and questions:
            directions.append(dict(text=message["content"], sentAt=timestamp(message)))
        elif message["role"] == "assistant" and not message.get("tool_calls"):
            if delegated_request(messages, index):
                continue
            # Automatic compaction can pin several verbatim instructions
            # before the summary. None of them is a question it answered.
            answer = message["content"]
            if answer.startswith("Earlier conversation summary:\n"):
                retained = [combined_question(q["content"], [item["text"] for item in directions])
                            for q, directions in questions]
                pairs.append(public_turn(None, answer, retained=retained,
                                         retained_at=[timestamp(q) for q, _ in questions], received_at=timestamp(message)))
            elif questions:
                pairs.append(answered(*questions[-1], answer, timestamp(message)))
            questions = []
    return pairs


def recorded(log):
    pairs = []
    question = None
    for entry in log:
        if entry["role"] == "user":
            if question is not None and question["turn"] == entry["turn"]:
                directions.append(dict(text=entry["content"], sentAt=entry.get("timestamp")))
            else:
                question, directions = entry, []
        elif entry["role"] == "assistant" and not entry.get("calls") and question is not None:
            pairs.append(answered(question, directions, entry["content"], entry.get("timestamp")))
            question = None
    return pairs


# Keep session objects on the server. Send the sidebar a display name and an ID it can
# return on a later request. JavaScript dates use milliseconds.
def catalog(session):
    items = session.available()
    rows = [dict(id=item.id, name=redact(item.name, session.credentials), kept=item.kept,
                 turns=item.turns, updated=item.updated // 1_000_000) for item in items]
    return {item.id: item for item in items}, rows
