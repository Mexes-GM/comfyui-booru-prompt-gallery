import json
import os

import pytest

from booru_bridge.storage import WorkflowStore, is_valid_id, make_id

API = {"1": {"class_type": "EmptyImage", "inputs": {}}}


def test_id_is_stable_and_safe():
    assert make_id("My Flow!") == make_id("My Flow!")
    assert make_id("My Flow!") != make_id("my flow")  # same slug, different hash
    assert is_valid_id(make_id("My Flow!"))
    assert make_id("My Flow!").startswith("my-flow-")


def test_id_edge_cases():
    long_id = make_id("a" * 500)
    assert len(long_id) <= 89 and is_valid_id(long_id)
    assert is_valid_id(make_id("日本語"))  # empty slug falls back
    assert is_valid_id(make_id("---"))


@pytest.mark.parametrize("bad", ["../x", "a/b", "a\\b", "..", "", "A", "a.json", "-a", "x" * 90, None, 3])
def test_invalid_ids(bad):
    assert not is_valid_id(bad)


def test_save_get_list_overwrite(tmp_path):
    s = WorkflowStore(str(tmp_path))
    assert s.list() == []
    a = s.save("First", {"nodes": []}, API)
    b = s.save("Second", None, API)
    assert s.get(a["id"])["ui"] == {"nodes": []}
    assert s.get(b["id"])["ui"] is None
    again = s.save("First", None, {"2": {"class_type": "X"}})
    assert again["id"] == a["id"]
    assert len(s.list()) == 2
    assert s.get(a["id"])["api"] == {"2": {"class_type": "X"}}
    assert s.list()[0]["id"] == a["id"]  # newest first or equal; overwritten is >= other
    assert not [f for f in os.listdir(s.dir) if f.startswith(".tmp-")]


def test_traversal_rejected(tmp_path):
    s = WorkflowStore(str(tmp_path))
    (tmp_path / "secret.json").write_text("{}")
    assert s.get("../../secret") is None
    assert s.get("..") is None


def test_corrupt_files_skipped(tmp_path):
    s = WorkflowStore(str(tmp_path))
    good = s.save("Good", None, API)
    os.makedirs(s.dir, exist_ok=True)
    with open(os.path.join(s.dir, "broken.json"), "w") as f:
        f.write("{not json")
    with open(os.path.join(s.dir, "wrong-shape.json"), "w") as f:
        json.dump({"id": "x"}, f)
    assert [w["id"] for w in s.list()] == [good["id"]]
    assert s.get("broken") is None


def test_hash_ignores_key_order_and_tracks_values():
    from booru_bridge.storage import api_hash
    a = {"1": {"class_type": "A", "inputs": {"x": 1, "y": 2}}, "2": {"class_type": "B", "inputs": {}}}
    b = {"2": {"inputs": {}, "class_type": "B"}, "1": {"inputs": {"y": 2, "x": 1}, "class_type": "A"}}
    assert api_hash(a) == api_hash(b)
    c = json.loads(json.dumps(a))
    c["1"]["inputs"]["x"] = 1.5
    assert api_hash(a) != api_hash(c)
    assert len(api_hash(a)) == 16


def test_same_graph_is_not_a_change(tmp_path):
    s = WorkflowStore(str(tmp_path))
    first = s.save("Flow", None, API, path="workflows/Flow.json")
    assert first["changed"] is True
    again = s.save("Flow", None, json.loads(json.dumps(API)))
    assert again["changed"] is False
    assert again["updated"] == first["updated"] and again["hash"] == first["hash"]
    assert s.get(first["id"])["path"] == "workflows/Flow.json"  # path kept when not given


def test_id_survives_a_rename(tmp_path):
    s = WorkflowStore(str(tmp_path))
    first = s.save("Old name", None, API, path="workflows/Old name.json")
    renamed = s.save("New name", None, None, wf_id=first["id"], path="workflows/New name.json", keep_graph=True)
    assert renamed["id"] == first["id"] and renamed["changed"] is True
    rec = s.get(first["id"])
    assert rec["name"] == "New name" and rec["api"] == API and rec["path"] == "workflows/New name.json"
    assert [w["id"] for w in s.list()] == [first["id"]]
    with pytest.raises(KeyError):
        s.save("x", None, None, wf_id="no-such-id", keep_graph=True)


def test_list_paths_only_on_request_and_old_records(tmp_path):
    s = WorkflowStore(str(tmp_path))
    os.makedirs(s.dir, exist_ok=True)
    # A record written by 0.1.x: no hash, no path.
    with open(os.path.join(s.dir, "legacy-00000000.json"), "w") as f:
        json.dump({"id": "legacy-00000000", "name": "Legacy", "updated": 5, "ui": None, "api": API}, f)
    from booru_bridge.storage import api_hash
    item = s.list()[0]
    assert item == {"id": "legacy-00000000", "name": "Legacy", "updated": 5, "hash": api_hash(API)}
    assert s.list(with_path=True)[0]["path"] is None
    # Saving it again with its id is not a change, and adds the hash to the file.
    assert s.save("Legacy", None, API, wf_id="legacy-00000000")["changed"] is False
    assert s.get("legacy-00000000")["hash"] == api_hash(API)
