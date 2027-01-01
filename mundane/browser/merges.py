"""Serve local merge plans through the primary chat's exclusive job queue."""

import re
import secrets
from math import isfinite

from .. import interaction
from ..merge import engine
from ..diagnostics import redact
from .operations import ERRORS


def valid_request(data, checks):
    if data.keys() != {"action", "revision", "request"} or not isinstance(data["request"], dict):
        return False
    request = data["request"]
    action = request.get("action")
    if action == "list":
        return request.keys() == {"action"}
    if action == "plan":
        return request.keys() == {"action", "options"} and engine.option_error(request["options"]) is None
    if not isinstance(request.get("id"), str) or not re.fullmatch("[a-f0-9]{32}", request["id"]):
        return False
    if action in ("open", "resume"):
        return request.keys() == {"action", "id"}
    fields = {"action", "id", "updated"}
    if action != "ask":
        updated = request.get("updated")
        if type(updated) not in (float, int) or not (0 < updated < 1e15 and isfinite(updated)):
            return False
    if action == "replan":
        return request.keys() == fields
    if action == "check":
        return (request.keys() == fields | {"name"} and isinstance(request["name"], str)
                and request["name"] in checks)
    if type(request.get("index")) is not int or request["index"] < 0:
        return False
    fields.add("index")
    if action in ("apply", "skip"):
        return request.keys() == fields
    if action == "draft":
        if "strategy" in request:
            if request["strategy"] != "reimplement" or "instructions" not in request:
                return False
            fields.add("strategy")
        return (request.keys() <= fields | {"target", "instructions"}
                and all(isinstance(request[k], str) and request[k].strip() and "\0" not in request[k]
                        and request[k].encode("utf-8") for k in request.keys() - fields))
    question = request.get("question")
    return (action == "ask" and request.keys() == {"action", "id", "index", "question"}
            and isinstance(question, str) and question.strip() and "\0" not in question
            and bool(question.encode("utf-8")))


def saved(chat):
    return redact(engine.saved(chat.context), chat.credentials)


def execute_merge(chat, request):

    def publish(record):
        # The engine emits display fields only. Publish an independent copy
        # so the next item cannot change a snapshot during serialization.
        view = redact(dict(record, directory=str(chat.context.workspace / record["directory"])), chat.credentials)
        with chat.lock:
            if view != chat.info.get("merge"):
                chat.revision += 1
                chat.info.update(merge=view, mergeRevision=chat.revision)

    def confirm(prompt):
        if redact(prompt, chat.credentials) != prompt:
            raise ValueError("Cannot preview this command without exposing a credential.")
        item = dict(id=secrets.token_urlsafe(24), turn=chat.sequence, kind="mergeCheck", prompt=prompt)
        return chat.wait_reply(item) == "yes"

    result = dict(action="merge", id=chat.sequence, task=request["action"])
    try:
        interaction.check_cancelled()
        if request["action"] != "list":
            publish(engine.run(chat.client, chat.merge_files, request, publish, confirm=confirm))
        chat.commit()
    except interaction.Cancelled:
        result["error"] = "Stopped. Saved plans are available in the sidebar."
    except ERRORS as error:
        result["error"] = str(error) or "Merge request failed."
    except (KeyError, TypeError, IndexError, OverflowError):
        result["error"] = "Invalid merge plan. Check saved data before reopening."
    try:
        plans = saved(chat)
    except ERRORS:
        plans = chat.info.get("mergePlans", [])
        result.setdefault("error", "Unable to refresh saved plans.")
    with chat.lock:
        if chat.remote:
            chat.info["uncertain"] = redact(chat.remote.uncertain, chat.credentials)
        chat.info["mergePlans"] = plans
        chat.finish(result, activity_key="mergeActivity", activity_error=result.get("error"))
        chat.info["mergeResult"] = chat.result
