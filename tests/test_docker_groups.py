import copy
import os
import subprocess
import sys
import tempfile
import unittest

import models
from container_inventory import group_containers
from docker_groups import (
    GroupConflict,
    GroupNotFound,
    assign_docker_targets,
    build_docker_board,
    create_docker_group,
    delete_docker_group,
    list_docker_groups,
    update_docker_group,
)


def make_snapshot():
    records = [
        {
            "Id": f"{1:064x}",
            "Names": ["/app-web-1"],
            "Image": "myapp/web:1.0",
            "State": "running",
            "Status": "Up 3 hours (healthy)",
            "Ports": [{"PrivatePort": 8080, "PublicPort": 18080, "Type": "tcp"}],
            "Labels": {"com.docker.compose.project": "myapp", "com.docker.compose.service": "web"},
        },
        {
            "Id": f"{2:064x}",
            "Names": ["/app-worker-1"],
            "Image": "myapp/worker:1.0",
            "State": "exited",
            "Status": "Exited (0) 2 days ago",
            "Ports": [],
            "Labels": {"com.docker.compose.project": "myapp", "com.docker.compose.service": "worker"},
        },
        {
            "Id": f"{3:064x}",
            "Names": ["/standalone-stopped"],
            "Image": "redis:7-alpine",
            "State": "created",
            "Status": "Created",
            "Ports": [{"PrivatePort": 6379, "Type": "tcp"}],
            "Labels": {},
        },
    ]
    snapshot = group_containers(records)
    snapshot["meta"] = {"has_snapshot": True, "partial": False, "stale": False, "expired": False, "error": None}
    return snapshot


class DockerGroupsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.previous = models.DB_PATH
        models.DB_PATH = os.path.join(self.temp.name, "test.db")
        self.addCleanup(setattr, models, "DB_PATH", self.previous)
        models.init_db()
        self.snapshot = make_snapshot()

    def test_group_crud_validation_and_case_insensitive_conflict(self):
        g1 = create_docker_group({"name": "核心服务", "description": "生产关键容器", "color": "emerald", "sort_order": 10})
        g2 = create_docker_group({"name": "实验测试", "color": "amber", "sort_order": 20})
        self.assertEqual([g["name"] for g in list_docker_groups()], ["核心服务", "实验测试"])

        with self.assertRaises(GroupConflict):
            create_docker_group({"name": "核心服务"})
        with self.assertRaises(GroupConflict):
            create_docker_group({"name": "  核心服务  "})

        create_docker_group({"name": "Database"})
        with self.assertRaises(GroupConflict):
            create_docker_group({"name": "database"})

        for bad in (
            {"name": ""},
            {"name": "x" * 61},
            {"name": "ok", "color": "neon"},
            {"name": "ok", "sort_order": -1},
            {"name": "ok", "sort_order": True},
            {"name": "ok", "extra": "denied"},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                create_docker_group(bad)

        updated = update_docker_group(g1["id"], {"name": "核心生产", "description": "已更新", "color": "indigo", "sort_order": 5})
        self.assertEqual(updated["name"], "核心生产")
        self.assertEqual(updated["sort_order"], 5)

        delete_docker_group(g2["id"])
        with self.assertRaises(GroupNotFound):
            delete_docker_group(g2["id"])

    def test_project_service_container_precedence_and_stopped_inclusion(self):
        before = copy.deepcopy(self.snapshot)
        prod = create_docker_group({"name": "生产环境", "color": "emerald", "sort_order": 10})
        stopped_grp = create_docker_group({"name": "停机观察", "color": "amber", "sort_order": 20})

        project = self.snapshot["projects"][0]
        web = next(c for c in project["containers"] if c["service"] == "web")
        worker = next(c for c in project["containers"] if c["service"] == "worker")
        standalone = self.snapshot["projects"][1]["containers"][0]

        # Assign entire Compose project -> both running web and exited worker move together
        assign_docker_targets([{"target_type": "project", "target_key": project["key"]}], prod["id"])
        board = build_docker_board(self.snapshot)
        self.assertEqual(self.snapshot, before)  # Never mutates cache snapshot
        self.assertEqual(board["summary"]["total"], 3)
        self.assertEqual(board["summary"]["running"], 1)
        self.assertEqual(board["summary"]["inactive"], 2)
        self.assertEqual(board["summary"]["grouped"], 2)
        self.assertEqual(board["summary"]["ungrouped"], 1)

        prod_section = next(g for g in board["groups"] if g["id"] == prod["id"])
        self.assertEqual(prod_section["summary"], {"total": 2, "running": 1, "inactive": 1, "unhealthy": 0})
        self.assertEqual({c["name"] for c in prod_section["containers"]}, {"app-web-1", "app-worker-1"})
        self.assertEqual(web["ports"], ["18080→8080/tcp"])

        # Move stopped worker out to stopped_grp via service_key; standalone to stopped_grp via container identity
        assign_docker_targets(
            [
                {"target_type": "service", "target_key": worker["service_key"]},
                {"target_type": "container", "target_key": standalone["identity"]},
            ],
            stopped_grp["id"],
        )
        board2 = build_docker_board(self.snapshot)
        prod_sec2 = next(g for g in board2["groups"] if g["id"] == prod["id"])
        stop_sec2 = next(g for g in board2["groups"] if g["id"] == stopped_grp["id"])
        self.assertEqual([c["name"] for c in prod_sec2["containers"]], ["app-web-1"])
        self.assertEqual({c["name"] for c in stop_sec2["containers"]}, {"app-worker-1", "standalone-stopped"})
        self.assertEqual(stop_sec2["summary"]["inactive"], 2)
        self.assertEqual(board2["ungrouped"]["summary"]["total"], 0)

        # Move worker explicitly to ungrouped (None) while project is still in prod
        assign_docker_targets([{"target_type": "service", "target_key": worker["service_key"]}], None)
        board3 = build_docker_board(self.snapshot)
        self.assertEqual([c["name"] for c in board3["ungrouped"]["containers"]], ["app-worker-1"])

        # Deleting a group does not fail and returns standalone to ungrouped
        delete_docker_group(stopped_grp["id"])
        board4 = build_docker_board(self.snapshot)
        self.assertEqual({c["name"] for c in board4["ungrouped"]["containers"]}, {"app-worker-1", "standalone-stopped"})

    def test_docker_page_and_api_auth_csrf_and_workflows(self):
        script = r'''
from unittest import mock
from app import app
from container_inventory import group_containers

records = [
    {"Id": "a" * 64, "Names": ["/web-running"], "Image": "nginx:1.27", "State": "running", "Status": "Up 1 hour (healthy)",
     "Ports": [{"PrivatePort": 80, "PublicPort": 8080, "Type": "tcp"}],
     "Labels": {"com.docker.compose.project": "demo", "com.docker.compose.service": "web"}},
    {"Id": "b" * 64, "Names": ["/job-stopped"], "Image": "alpine:3.20", "State": "exited", "Status": "Exited (0) 3 days ago",
     "Ports": [], "Labels": {}},
]
snapshot = group_containers(records)
snapshot["meta"] = {"has_snapshot": True, "partial": False, "stale": False, "expired": False, "error": None}
client = app.test_client()

# Unauthenticated requests redirect to login
assert client.get("/docker").status_code == 302
assert client.get("/api/docker/board").status_code == 302
assert client.post("/api/docker/groups", json={"name": "unauth"}).status_code == 302

with client.session_transaction() as sess:
    sess["logged_in"] = True
    sess["_csrf_token"] = "csrf-test-token"

page = client.get("/docker")
assert page.status_code == 200
html = page.get_data(as_text=True)
assert "Docker 服务" in html
assert 'href="/docker"' in html
assert "docker-board.js" in html

headers = {"X-CSRF-Token": "csrf-test-token"}
with mock.patch("app.container_inventory_cache.get", return_value=snapshot):
    # CSRF required
    assert client.post("/api/docker/groups", json={"name": "no-csrf"}).status_code == 403
    assert client.post("/api/docker/groups", json={"name": "bad-csrf"},
                       headers={"X-CSRF-Token": "é"}).status_code == 403

    # Create group
    res = client.post("/api/docker/groups", json={"name": "核心服务", "color": "emerald", "sort_order": 10}, headers=headers)
    assert res.status_code == 201, res.get_data(as_text=True)
    body = res.get_json()
    gid = body["group"]["id"]
    assert len(body["groups"]) == 1
    assert body["ungrouped"]["summary"]["total"] == 2
    assert body["ungrouped"]["summary"]["inactive"] == 1

    # Duplicate name -> 409
    assert client.post("/api/docker/groups", json={"name": "核心服务"}, headers=headers).status_code == 409

    # Assign stopped standalone container + compose project
    assign = client.post("/api/docker/assignments", json={
        "targets": [
            {"target_type": "project", "target_key": "compose:demo"},
            {"target_type": "container", "target_key": "b" * 64},
        ],
        "group_id": gid,
    }, headers=headers)
    assert assign.status_code == 200, assign.get_data(as_text=True)
    board = assign.get_json()
    assert board["groups"][0]["summary"]["total"] == 2
    assert board["groups"][0]["summary"]["running"] == 1
    assert board["groups"][0]["summary"]["inactive"] == 1
    assert board["ungrouped"]["summary"]["total"] == 0

    assert client.post("/api/docker/assignments", json={
        "targets": [{"target_type": ["container"], "target_key": "bad"}],
        "group_id": gid,
    }, headers=headers).status_code == 400

    # Invalid target -> 404
    assert client.post("/api/docker/assignments", json={
        "targets": [{"target_type": "container", "target_key": "f" * 64}],
        "group_id": gid,
    }, headers=headers).status_code == 404

    # Rename group
    upd = client.put(f"/api/docker/groups/{gid}", json={"name": "基础服务", "description": "说明", "color": "sky", "sort_order": 5}, headers=headers)
    assert upd.status_code == 200
    assert upd.get_json()["groups"][0]["name"] == "基础服务"

    # Delete group -> containers return to ungrouped
    dele = client.delete(f"/api/docker/groups/{gid}", headers=headers)
    assert dele.status_code == 200
    assert dele.get_json()["groups"] == []
    assert dele.get_json()["ungrouped"]["summary"]["total"] == 2
'''
        env = {
            **os.environ,
            "EYES_DB_PATH": os.path.join(self.temp.name, "api.db"),
            "EYES_ENABLE_SCHEDULED_CHECKS": "0",
            "EYES_ENABLE_WATCH_MONITOR": "0",
        }
        process = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)


if __name__ == "__main__":
    unittest.main()
