"""Workflow files under <user dir>/default/booru_bridge/workflows/<id>.json."""
import hashlib
import json
import logging
import os
import re
import tempfile
import time

log = logging.getLogger("booru_prompt_gallery")

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,88}$")


def make_id(name):
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:80].strip("-") or "workflow"
    return slug + "-" + hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]


def is_valid_id(wf_id):
    return isinstance(wf_id, str) and ID_RE.match(wf_id) is not None


def api_hash(api):
    """Short hash of the API graph. Key order does not matter; any value change does."""
    text = json.dumps(api, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _is_record(d):
    return (isinstance(d, dict) and isinstance(d.get("id"), str) and isinstance(d.get("name"), str)
            and isinstance(d.get("updated"), int) and isinstance(d.get("api"), dict))


def _hash_of(record):
    stored = record.get("hash")
    return stored if isinstance(stored, str) and stored else api_hash(record["api"])


def summary(record, with_path=False):
    item = {"id": record["id"], "name": record["name"], "updated": record["updated"], "hash": _hash_of(record)}
    if with_path:
        path = record.get("path")
        item["path"] = path if isinstance(path, str) else None
    return item


class WorkflowStore:
    def __init__(self, user_dir):
        self.dir = os.path.join(user_dir, "default", "booru_bridge", "workflows")
        self._last_updated = 0

    def _next_updated(self):
        """Milliseconds, strictly increasing within this process, so two saves never tie."""
        self._last_updated = max(int(time.time() * 1000), self._last_updated + 1)
        return self._last_updated

    def _path(self, wf_id):
        return os.path.join(self.dir, wf_id + ".json")

    def _write(self, record):
        os.makedirs(self.dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".tmp-", suffix=".part")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(record, f, ensure_ascii=False)
            os.replace(tmp, self._path(record["id"]))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def save(self, name, ui, api, wf_id=None, path=None, keep_graph=False):
        """Creates or replaces a record and returns its summary plus `changed`.

        `wf_id` updates that record, so a renamed workflow keeps its id; without it the id
        comes from the name, as in 0.1.x. `changed` is True when the name or the API graph
        differ from what was stored, and only then does `updated` move. With `keep_graph`
        the stored ui and api stay (a rename that brings no graph); the record must exist.
        """
        wf_id = wf_id if is_valid_id(wf_id) else make_id(name)
        existing = self.get(wf_id)
        if keep_graph:
            if existing is None:
                raise KeyError(wf_id)
            ui, api = existing.get("ui"), existing["api"]
        new_hash = api_hash(api)
        changed = existing is None or existing["name"] != name or _hash_of(existing) != new_hash
        if path is None and existing is not None:
            path = existing.get("path")
        record = {
            "id": wf_id,
            "name": name,
            "updated": self._next_updated() if changed else existing["updated"],
            "hash": new_hash,
            "path": path if isinstance(path, str) else None,
            "ui": ui,
            "api": api,
        }
        same_file = (not changed and existing.get("ui") == ui and existing.get("path") == record["path"]
                     and existing.get("hash") == new_hash)
        if not same_file:
            self._write(record)
        return {**summary(record), "changed": changed}

    def get(self, wf_id):
        if not is_valid_id(wf_id):
            return None
        path = self._path(wf_id)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            log.warning("Skipping unreadable workflow file %s: %s", path, e)
            return None
        return data if _is_record(data) else None

    def list(self, with_path=False):
        try:
            names = os.listdir(self.dir)
        except FileNotFoundError:
            return []
        items = []
        for fname in names:
            if not fname.endswith(".json"):
                continue
            data = self.get(fname[:-5])
            if data is None:
                log.warning("Skipping corrupt or invalid workflow file %s", fname)
                continue
            items.append(summary(data, with_path))
        items.sort(key=lambda w: w["updated"], reverse=True)
        return items
