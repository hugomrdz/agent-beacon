"""Read runtime flags and outstanding questions from the local Codex session."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import time


class Runtime:
    def __init__(self, socket):
        self.socket = socket
        self.request_id = 0
        self.call("initialize", {
            "clientInfo": {"name": "agent_beacon", "title": "Agent Beacon", "version": "1.0"},
            "capabilities": None,
        })
        socket.send(json.dumps({"method": "initialized"}))

    def call(self, method, params):
        self.request_id += 1
        self.socket.send(json.dumps({"id": self.request_id, "method": method, "params": params}))
        deadline = time.monotonic() + 2
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(method)
            message = json.loads(self.socket.recv(timeout=remaining))
            # Ignore all incoming requests, even with an ID that matches our own.
            if "method" in message or message.get("id") != self.request_id:
                continue
            if "error" in message:
                raise RuntimeError(f"Codex rejected {method}")
            return message["result"]

    def statuses(self):
        cursor = None
        result = {}
        while True:
            page = self.call("thread/loaded/list", {"cursor": cursor})
            for thread_id in page["data"]:
                response = self.call("thread/read", {"threadId": thread_id, "includeTurns": False})
                thread = response["thread"]
                # Never use preview, which can contain the user's first prompt.
                result[thread_id] = {
                    **thread["status"], "provider": "Codex", "id": thread_id,
                    "name": thread.get("name") or thread.get("agentNickname") or "",
                    "cwd": thread.get("cwd") or "", "parent": thread.get("parentThreadId"),
                }
            cursor = page.get("nextCursor")
            if not cursor:
                return result


def _followed_by_chat(db, thread, turn, ordinal):
    """A direct typed follow-up and a normal assistant response supersede a card.

    Codex doesn't persist a dismissal when someone moves on in chat. Look at
    the next two visible messages only. Never let a tool, a bare progress
    update, or a structured reply meant for a different card clear this one.
    """
    rows = db.execute("""
        SELECT CASE
            WHEN item_type='userMessage'
             AND length(json_extract(item_json,'$.clientId'))>0
             AND json_array_length(item_json,'$.content')=1
             AND json_extract(item_json,'$.content[0].type')='text'
             AND instr(item_json, 'send_user_message_question_reply')=0
             AND substr(ltrim(json_extract(item_json,'$.content[0].text'),
                              char(9,10,13,32)),1,1) NOT IN ('', '<')
            THEN 'typed'
            WHEN item_type='agentMessage'
             AND json_extract(item_json,'$.delivery') IS NOT 'async'
             AND json_extract(item_json,'$.phase') IN ('commentary','final_answer')
            THEN 'response'
        END
        FROM thread_items
        WHERE thread_id=? AND turn_id=? AND rollout_ordinal>?
          AND item_type IN ('userMessage','agentMessage')
        ORDER BY rollout_ordinal LIMIT 2
    """, (thread, turn, ordinal))
    return rows.fetchall() == [("typed",), ("response",)]


def pending_questions(db, thread, turn):
    """Match each async question to its own reply, even as the turn keeps working."""
    prompts = db.execute("""
        SELECT item_id, json_array_length(item_json, '$.questions'), rollout_ordinal
        FROM thread_items
        WHERE thread_id=? AND turn_id=? AND item_type='agentMessage'
          AND json_extract(item_json, '$.delivery')='async'
          AND json_type(item_json, '$.questions')='array'
    """, (thread, turn))
    pending = {call: (ordinal, set(range(count))) for call, count, ordinal in prompts if count}
    if not pending:
        return False

    # Project only IDs out of Codex's reply envelopes. Keep question and answer
    # text in SQLite, and ignore unrelated user messages and malformed replies.
    replies = db.execute("""
        WITH parts AS (
            SELECT trim(json_extract(part.value, '$.text'), char(9,10,13,32)) AS raw
            FROM thread_items, json_each(item_json, '$.content') AS part
            WHERE thread_id=:thread AND turn_id=:turn AND item_type='userMessage'
              AND part.type='object' AND json_extract(part.value, '$.type')='text'
        ), messages AS (
            SELECT CASE WHEN substr(raw,1,length(:ide))=:ide AND instr(raw,:request)>0
                THEN ltrim(substr(raw,instr(raw,:request)+length(:request)),char(9,10,13,32))
                ELSE raw END AS text FROM parts
        ), envelopes AS (
            SELECT substr(text, length(:start)+1, length(text)-length(:start)-length(:end)) AS body
            FROM messages WHERE substr(text, 1, length(:start))=:start
                              AND substr(text, -length(:end))=:end
        )
        SELECT json_extract(answer.value, '$.questionItemId')
        FROM envelopes, json_each(CASE
            WHEN NOT json_valid(body) THEN '[]'
            WHEN json_type(body)='object' THEN '['||body||']'
            ELSE body END) AS answer
        WHERE answer.type='object'
    """, {"thread": thread, "turn": turn, "ide": "# Context from my IDE setup:\n",
          "request": "\n## My request for Codex:\n", "start": "<send_user_message_question_reply>",
          "end": "</send_user_message_question_reply>"})
    for (encoded,) in replies:
        if not isinstance(encoded, str):
            continue
        if encoded in pending:  # Older clients sent one message ID for the whole card.
            del pending[encoded]
            continue
        try:
            key = json.loads(encoded)
        except (ValueError, RecursionError):
            continue
        if (isinstance(key, list) and len(key) == 3 and key[0] == "request_user_input_async"
                and isinstance(key[1], str) and type(key[2]) is int):
            if key[1] in pending:
                pending[key[1]][1].discard(key[2])
    return any(indices and not _followed_by_chat(db, thread, turn, ordinal)
               for ordinal, indices in pending.values())


def local_activity(home, live=None):
    """Supplement live flags, or use writer locks for activity if the socket is down."""
    database = home / "thread_history_1.sqlite"
    locks = home / "thread-writer-locks"
    if live is None:
        if not locks.is_dir():
            return None
        candidates = [lock.stem for lock in locks.glob("*.lock") if not lock.name.startswith(".")]
        statuses = {}
    else:
        candidates = [thread for thread, status in live.items() if status["type"] == "active"]
        if not candidates:
            return live
        statuses = live.copy()
    if not database.is_file():
        return live
    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            db.execute("BEGIN")  # Keep turn status, questions and replies in one read snapshot.
            for thread in candidates:
                row = db.execute(
                    "SELECT status, turn_id FROM thread_turns WHERE thread_id=? "
                    "ORDER BY rollout_ordinal DESC LIMIT 1", (thread,)
                ).fetchone()
                if not row or row[0] != "inProgress":
                    continue
                status = statuses.setdefault(thread, {"type": "active", "activeFlags": []})
                flags = status.get("activeFlags", [])
                try:
                    if "waitingOnUserInput" not in flags and pending_questions(db, thread, row[1]):
                        statuses[thread] = {**status, "activeFlags": [*flags, "waitingOnUserInput"]}
                except sqlite3.Error:
                    # A missing or incompatible item index must not hide activity or approvals.
                    continue
    except sqlite3.Error:
        return live
    return statuses


class Codex:
    def __init__(self):
        self.home = Path(os.getenv("CODEX_HOME") or "~/.codex").expanduser().absolute()
        self.connection = self.runtime = None
        self.retry_at = 0
        self.problem = ""

    def close(self):
        if self.connection is not None:
            self.connection.close()
        self.connection = self.runtime = None

    def sample(self):
        if time.monotonic() >= self.retry_at:
            try:
                if self.connection is None:
                    from websockets.sync.client import unix_connect

                    path = self.home / "app-server-control" / "app-server-control.sock"
                    self.connection = unix_connect(str(path), open_timeout=2, close_timeout=0.5)
                    self.runtime = Runtime(self.connection)
                live = self.runtime.statuses()
            except Exception as exc:
                # Both transport failures and incompatible API versions can be transient.
                self.close()
                self.retry_at = time.monotonic() + 5
                self.problem = ("install dependencies with ./beacon probe"
                                if isinstance(exc, ModuleNotFoundError) else type(exc).__name__)
            else:
                return local_activity(self.home, live), "live"
        local = local_activity(self.home)
        mode = "local history" if local is not None else "offline"
        return local or {}, f"{mode} ({self.problem}, no approval alerts)"
