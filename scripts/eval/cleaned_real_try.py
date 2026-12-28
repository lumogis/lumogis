# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-1128: twelve invented questions through a running Lumogis with names and numbers hidden.

An opt-in check before a release, not a test. It asks the way the page does: prepare, look at the
text, approve exactly that text, read the answer. Four more questions must stay at home. All people
and papers in ``fixtures/lum1128_try.jsonl`` are invented. Each question gets a chat of its own,
which is deleted at the end. Use a test member without documents or notes: the run does not start
while the member can see a document, and a text that holds anything else than the invented papers
is not sent. A file that was sent is filed in the Library; the script deletes it again, and only
it (same name, same bytes), and stops when it cannot.

Needs the text cleaner on, the privacy level
"Online AI, cleaned", and for ``--send`` the key of an online model. Standard library only::

    LUMOGIS_TRY_EMAIL=… LUMOGIS_TRY_PASSWORD=… python scripts/eval/cleaned_real_try.py \\
        --base-url http://localhost --send --out /tmp/try.json

``still visible`` lists the invented private words that the hidden text still shows. That is what a
member would see and could hide; it is not a leak, but the fewer the better. A difference between
the text that was shown and the text Core says it sent, or a paper that did not stay home, is a
failure. Nobody watches the network here: "sent" is what Core kept with the answer.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

CASES = Path(__file__).resolve().parent / "fixtures" / "lum1128_try.jsonl"


class Lumogis:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.token = ""

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        raw: bytes | None = None,
        kind: str = "application/json",
        timeout: float = 180,
    ) -> tuple[int, str]:
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        headers = {"Origin": self.base}
        if data is not None:
            headers["Content-Type"] = kind
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    def json(self, method: str, path: str, body: Any = None) -> Any:
        status, text = self.call(method, path, body)
        if status >= 400:
            raise SystemExit(f"{method} {path} answered {status}: {text[:300]}")
        return json.loads(text) if text else None

    def sign_in(self, email: str, password: str) -> None:
        got = self.json("POST", "/api/v1/auth/login", {"email": email, "password": password})
        self.token = got["access_token"]

    def documents(self) -> list[dict]:
        """What the member can see in the Library, unfinished and shared ones included."""
        return self.json("GET", "/api/v1/documents?limit=100")["documents"]

    def remove_filed(self, name: str, text: str, wait: float = 180) -> bool:
        """Delete the document a sent file became. ``False`` when it is not gone in time.

        A sent file is filed after the answer. Only a document with the case's name and the
        very bytes of the case's file is deleted.
        """
        ours = hashlib.sha256(text.encode()).hexdigest()
        until = time.monotonic() + wait
        while True:
            for doc in self.documents():
                if doc["display_name"] != name or doc["status"] == "indexing":
                    continue
                if doc["document_id"] is None:
                    continue
                path = f"/api/v1/documents/{doc['document_id']}"
                if self.json("GET", path)["file_hash"] == ours:
                    return bool(self.json("DELETE", path)["deleted"])
            if time.monotonic() >= until:
                return False
            time.sleep(2)

    def attach(self, name: str, text: str) -> str:
        edge = uuid.uuid4().hex
        raw = (
            f'--{edge}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
            f"Content-Type: text/plain\r\n\r\n{text}\r\n--{edge}--\r\n"
        ).encode()
        status, said = self.call(
            "POST",
            "/api/v1/chat/attachments",
            raw=raw,
            kind=f"multipart/form-data; boundary={edge}",
        )
        if status >= 400:
            raise SystemExit(f"attaching {name} answered {status}: {said[:300]}")
        file_id = json.loads(said)["attachment_id"]
        for _ in range(60):
            state = self.json("GET", f"/api/v1/chat/attachments/{file_id}")["status"]
            if state == "ready":
                return file_id
            if state == "failed":
                raise SystemExit(f"{name} could not be read")
            time.sleep(1)
        raise SystemExit(f"{name} was not read within a minute")


def answer_of(stream: str) -> str:
    out = []
    for line in stream.splitlines():
        if line.startswith("data: {"):
            for choice in json.loads(line[6:]).get("choices") or []:
                out.append((choice.get("delta") or {}).get("content") or "")
    return "".join(out)


def ask(api: Lumogis, case: dict, model: str, send: bool) -> dict:
    file = case.get("file")
    ids = [api.attach(file["name"], file["text"])] if file else []
    chat = str(uuid.uuid4())
    try:
        return _ask(api, case, model, send, ids, chat)
    finally:
        api.call("DELETE", f"/api/v1/conversations/{chat}")
        for file_id in ids:  # already gone with its chat after a send
            api.call("DELETE", f"/api/v1/chat/attachments/{file_id}")


def _ask(api: Lumogis, case: dict, model: str, send: bool, ids: list[str], chat: str) -> dict:
    row: dict[str, Any] = {"id": case["id"], "problems": []}
    body = {
        "model": model,
        "question": case["question"],
        "conversation_id": chat,
        "attachment_ids": ids,
    }
    started = time.monotonic()
    while True:
        status, text = api.call("POST", "/api/v1/chat/cleaned", body)
        if status != 429:
            break
        time.sleep(10)
        started = time.monotonic()
    row["seconds"] = round(time.monotonic() - started, 1)
    if status != 200:
        row["problems"].append(f"prepare answered {status}: {text[:200]}")
        return row
    got = json.loads(text)
    row["state"] = got["state"]
    row["left_out"] = [f"{x['kind']}: {x['reason']}" for x in got["left_out"]]
    preview = got.get("preview")
    seen = "" if preview is None else preview["system"] + preview["text"]
    row["still_visible"] = [v for v in case["private"] if v in seen]
    row["hidden"] = 0 if preview is None else preview["hidden_items"]
    row["text"] = "" if preview is None else preview["text"]
    extracts = [p for p in (preview or {}).get("parts", []) if p["kind"] == "extract"]
    if case.get("home"):
        # The paper stays home. The bare question may still be asked when nothing in it is private.
        if row["still_visible"] or extracts or (preview is not None and not ids):
            row["problems"].append("should have stayed home")
        return row
    if preview is None:
        row["problems"].append(f"stayed home: {got.get('reason')}")
        return row
    if any(p["source"] != (case.get("file") or {}).get("name") for p in extracts):
        row["problems"].append("not sent: holds something from this member's own Library or notes")
        return row
    if not send:
        return row
    status, stream = api.call(
        "POST",
        f"/api/v1/chat/cleaned/{preview['id']}/send",
        {"digest": preview["digest"], "user_message_id": str(uuid.uuid4())},
    )
    file = case.get("file")
    if status == 200 and file and not api.remove_filed(file["name"], file["text"]):
        row["leftover"] = True
        row["problems"].append(f"{file['name']} is left in the Library: delete it there")
    row["answer"] = answer_of(stream) if status == 200 else ""
    if not row["answer"]:
        row["problems"].append(f"no answer ({status}): {stream[:200]}")
        return row
    row["missing"] = [v for v in case["back"] if v not in row["answer"]]
    row["labels_left"] = [i["label"] for i in preview["items"] if i["label"] in row["answer"]]
    turns = api.json("GET", f"/api/v1/conversations/{chat}")["messages"]
    kept = api.json("GET", f"/api/v1/chat/cleaned/sent/{chat}/{turns[-1]['message_id']}")
    if (kept["system"], kept["text"]) != (preview["system"], preview["text"]):
        row["problems"].append("the sent text is not the text that was shown")
    return row


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base-url", default="http://localhost")
    ap.add_argument("--model", default="auto", help="an id from GET /api/v1/models, or auto")
    ap.add_argument("--send", action="store_true", help="really ask the online model")
    ap.add_argument("--out", type=Path, help="also write every text and answer here")
    args = ap.parse_args()
    api = Lumogis(args.base_url)
    api.sign_in(os.environ["LUMOGIS_TRY_EMAIL"], os.environ["LUMOGIS_TRY_PASSWORD"])
    cases = [json.loads(line) for line in CASES.read_text(encoding="utf-8").splitlines() if line]
    if api.documents():
        raise SystemExit(
            "This member can see documents in the Library (their own, shared ones or ones still "
            "being read). Use a test member who sees none."
        )
    rows = []
    for case in cases:
        rows.append(ask(api, case, args.model, args.send))
        if rows[-1].get("leftover"):
            print("Stopped: a file of this run is left in the Library.", file=sys.stderr)
            break
    print("| question | result | hidden | still visible | names back | seconds |")
    print("| --- | --- | --- | --- | --- | --- |")
    for r in rows:
        back = (
            "-"
            if "missing" not in r
            else ("yes" if not r["missing"] else "not: " + ", ".join(r["missing"]))
        )
        if r.get("labels_left"):
            back += f" (labels left: {', '.join(r['labels_left'])})"
        result = "; ".join(r["problems"]) or r["state"]
        print(
            f"| {r['id']} | {result} | {r.get('hidden', 0)} | "
            f"{', '.join(r.get('still_visible', [])) or '-'} | {back} | {r['seconds']} |"
        )
    if args.out:
        args.out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if any(r["problems"] for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
