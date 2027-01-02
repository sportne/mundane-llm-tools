"""Project a validated session into a transcript without exposing tool payloads."""

from ..context import combined_question, dialogue
from ..diagnostics import redact
from ..history import entries
from ..message_times import reply_model, timestamp


def public_turn(question, answer, *, model=None, retained=None, error=None, writes=None,
                sent_at=None, received_at=None, retained_at=None, original_question=None, directions=None):
    """Only these fields belong in transcript pages and downloads."""
    turn = dict(question=question, retained=retained or [], answer=answer, error=error, writes=writes or [],
                sentAt=sent_at, receivedAt=received_at, retainedAt=retained_at or [])
    if model:
        turn["model"] = model
    if directions:
        turn.update(originalQuestion=original_question, directions=directions)
    return turn


def restore_work(turns, session):
    """Show historical outcomes only beside the corresponding saved exchange."""
    by_sent = {}
    for turn in turns:
        by_sent.setdefault((turn["sentAt"], bool(turn["error"])), []).append(turn)
    for item in session.work:
        if item["sent"] is None:
            continue  # The send time was reused.
        candidates = by_sent.get((item["sent"], item["state"] != "answered"), [])
        if len(candidates) != 1:
            continue  # Compacted or ambiguous receipts remain in Recent operations.
        turn = candidates[0]
        turn["writes"].append(dict(write=item["outcome"], at=item["at"], text=item["name"],
                                   change=None, historical=True))
    if turns and turns[-1]["error"] and turns[-1]["writes"]:
        turn = turns[-1]
        reason = {"failed": "Request failed.", "stopped": "Stopped."}.get(session.work[-1]["state"],
                                                                         "No saved reply.")
        outcomes = [item["write"] for item in turn["writes"]]
        counts = f"Recorded saves: {outcomes.count('saved')}. Commands passed: {outcomes.count('command')}."
        if "commandUnknown" in outcomes or "unknown" in outcomes:
            guidance = "Inspect files and running processes before retrying. An outcome is unknown."
        else:
            guidance = "Check current files before retrying. These are historical results."
        turn["error"] = f"{reason} {counts} {guidance}"


def answered(question, directions, answer, received_at, model):
    text = combined_question(question["content"], [item["text"] for item in directions])
    return public_turn(text, answer, sent_at=question.get("timestamp", timestamp(question)), received_at=received_at,
                       original_question=question["content"], directions=directions, model=model)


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
    for questions, message, summary in dialogue(messages):
        answer = message["content"]
        if summary:
            retained = [combined_question(q["content"], [item["text"] for item in directions])
                        for q, directions in questions]
            pairs.append(public_turn(None, answer, retained=retained,
                                     retained_at=[timestamp(q) for q, _ in questions], received_at=timestamp(message)))
        else:
            pairs.append(answered(*questions[-1], answer, timestamp(message), reply_model(message)))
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
            pairs.append(answered(question, directions, entry["content"], entry.get("timestamp"), entry.get("model")))
            question = None
    return pairs


# Keep session objects on the server. Send the sidebar a display name and an ID it can
# return on a later request. JavaScript dates use milliseconds.
def catalog(session):
    items = session.available()
    rows = [dict(id=item.id, name=redact(item.name, session.credentials), kept=item.kept,
                 turns=item.turns, updated=item.updated // 1_000_000) for item in items]
    return {item.id: item for item in items}, rows
