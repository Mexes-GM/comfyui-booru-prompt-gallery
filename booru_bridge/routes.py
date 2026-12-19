"""HTTP routes under /booru_bridge. Only aiohttp is imported here."""
import json
import logging

from aiohttp import web

from .storage import WorkflowStore, is_valid_id, summary
from .version import __version__

log = logging.getLogger("booru_prompt_gallery")

MAX_BODY = 20 * 1024 * 1024
MAX_PATH = 512

# What this version can do, for clients that adapt to it. "sync": records carry a hash,
# POST accepts id and path, and a change is announced over ComfyUI's websocket.
FEATURES = ("sync",)

# Sent to every connected client when a saved workflow changes.
UPDATED_EVENT = "booru_bridge.workflow_updated"


class BridgeState:
    def __init__(self, allowed, middleware_status, user_dir, notify=None):
        self.allowed = frozenset(allowed)
        self.middleware_status = middleware_status
        self.store = WorkflowStore(user_dir)
        # notify(event, data): broadcasts over ComfyUI's websocket. None in unit tests.
        self.notify = notify


def _err(status, message):
    return web.json_response({"error": message}, status=status)


def is_same_origin_or_absent(request):
    """True when there is no Origin header, or Origin equals this server's own Host."""
    origin = request.headers.get("Origin")
    if origin is None:
        return True
    host = request.headers.get("Host", "").lower()
    if not host:
        return False
    return origin.lower() in ("http://" + host, "https://" + host)


def validate_workflow(body, renaming=False):
    """Returns an error message, or None when the body is valid.

    With `renaming`, `api` and `ui` may be left out: the stored graph is kept.
    """
    if not isinstance(body, dict):
        return "Body must be a JSON object."
    name = body.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 120:
        return "name must be a string of 1-120 characters."
    wf_id = body.get("id")
    if wf_id is not None and not is_valid_id(wf_id):
        return "id must be a workflow id from this bridge."
    path = body.get("path")
    if path is not None and (not isinstance(path, str) or not 1 <= len(path) <= MAX_PATH
                             or any(c in path for c in "\x00\r\n")):
        return "path must be a string of 1-%d characters." % MAX_PATH
    if renaming and "api" not in body:
        return None
    api = body.get("api")
    if not isinstance(api, dict) or not api:
        return "api must be a non-empty object."
    for key, node in api.items():
        if not isinstance(node, dict) or not isinstance(node.get("class_type"), str):
            return "api node %r must be an object with a string class_type." % (key,)
    ui = body.get("ui")
    if ui is not None and not isinstance(ui, dict):
        return "ui must be an object or null."
    return None


def register(routes, state):
    @routes.get("/booru_bridge/info")
    async def info(request):
        return web.json_response({
            "version": __version__,
            "origins": sorted(state.allowed),
            "middleware": state.middleware_status,
            "features": list(FEATURES),
        })

    @routes.get("/booru_bridge/workflows")
    async def list_workflows(request):
        # The ComfyUI file path is only for ComfyUI's own page, which links saves to records.
        return web.json_response({"workflows": state.store.list(with_path=is_same_origin_or_absent(request))})

    @routes.get("/booru_bridge/workflows/{id}")
    async def get_workflow(request):
        rec = state.store.get(request.match_info["id"])
        if rec is None:
            return _err(404, "Workflow not found.")
        out = {k: rec.get(k) for k in ("id", "name", "updated", "ui", "api")}
        out["hash"] = summary(rec)["hash"]
        return web.json_response(out)

    @routes.post("/booru_bridge/workflows")
    async def save_workflow(request):
        # Allowlisted web origins may read but not write: the bridge middleware skips
        # ComfyUI's own origin check for them, so the check lives here.
        if not is_same_origin_or_absent(request):
            return _err(403, "Writing workflows from another origin is not allowed.")
        if request.content_length is not None and request.content_length > MAX_BODY:
            return _err(413, "Body is larger than 20 MB.")
        raw = await request.read()
        if len(raw) > MAX_BODY:
            return _err(413, "Body is larger than 20 MB.")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return _err(400, "Body is not valid JSON.")
        renaming = isinstance(body, dict) and "api" not in body and body.get("id") is not None
        problem = validate_workflow(body, renaming=renaming)
        if problem:
            return _err(400, problem)
        try:
            saved = state.store.save(body["name"].strip(), body.get("ui"), body.get("api"),
                                     wf_id=body.get("id"), path=body.get("path"), keep_graph=renaming)
        except KeyError:
            return _err(404, "Workflow not found.")
        except OSError as e:
            log.error("Could not save workflow: %s", e)
            return _err(500, "Could not save the workflow.")
        if saved["changed"] and state.notify is not None:
            try:
                state.notify(UPDATED_EVENT, {k: saved[k] for k in ("id", "name", "updated", "hash")})
            except Exception as e:  # a broken socket must not fail the save
                log.warning("Could not announce the workflow update: %s", e)
        return web.json_response(saved)
