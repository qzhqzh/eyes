import copy
import os
import subprocess
import sys
import tempfile
import unittest

import models
from container_inventory import group_containers
from container_metadata import (
    MetadataConflict, annotate_inventory, read_annotations, save_annotation, validate_metadata, valid_targets,
)


def inventory(number=1, project="project", oneoff=False):
    result = group_containers([{
        "Id": f"{number:064x}", "Names": ["/example-web-1"], "Image": "example:latest",
        "State": "running", "Status": "Up 1 hour",
        "Labels": {"com.docker.compose.project": project, "com.docker.compose.service": "web",
                   "com.docker.compose.oneoff": str(oneoff)},
    }])
    result["meta"] = {"has_snapshot": True, "partial": False, "stale": False, "expired": False}
    return result


def annotation(**changes):
    return {"category": "customer_production", "retention": "must_keep", "tags": ["客户"], "notes": "保留数据", **changes}


class ContainerMetadataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.previous = models.DB_PATH
        models.DB_PATH = os.path.join(self.temp.name, "test.db")
        self.addCleanup(setattr, models, "DB_PATH", self.previous)
        models.init_db()
        self.snapshot = inventory()
        self.item = self.snapshot["projects"][0]["containers"][0]

    def test_additive_idempotent_migration_preserves_checks_and_settings(self):
        models.add_check_item("http", "Entry", "https://example.test/")
        models.set_setting("dashboard_refresh_interval", "30")
        save_annotation("project", "compose:project", 0, annotation())
        models.init_db()
        models.init_db()
        self.assertEqual(len(read_annotations()), 1)
        self.assertEqual([row["name"] for row in models.get_check_items("http")], ["Entry"])
        self.assertEqual(models.get_setting("dashboard_refresh_interval"), "30")

    def test_project_inheritance_instance_override_protection_and_reset(self):
        save_annotation("project", "compose:project", 0, annotation())
        initial = annotate_inventory(self.snapshot)["projects"][0]["containers"][0]
        self.assertEqual(initial["annotation_origin"], "project")
        save_annotation("container", self.item["identity"], 0, annotation(category="temporary", retention="cleanup_candidate", tags=["验证"]))
        result = annotate_inventory(self.snapshot)["projects"][0]["containers"][0]
        self.assertEqual(result["annotation"]["category"], "temporary")
        self.assertEqual(result["annotation"]["retention"], "must_keep")
        self.assertTrue(result["protection_inherited"])
        save_annotation("container", self.item["identity"], 1, None)
        result = annotate_inventory(self.snapshot)["projects"][0]["containers"][0]
        self.assertEqual(result["annotation_origin"], "project")
        self.assertEqual(result["annotation_records"]["container"]["revision"], 2)

    def test_component_survives_recreation_but_single_instance_does_not(self):
        save_annotation("service", self.item["service_key"], 0, annotation(category="long_term_test", retention="review"))
        save_annotation("container", self.item["identity"], 0, annotation(category="temporary"))
        recreated = annotate_inventory(inventory(2))
        item = recreated["projects"][0]["containers"][0]
        self.assertEqual(item["annotation"]["category"], "long_term_test")
        self.assertEqual(item["annotation_origin"], "service")
        self.assertEqual(recreated["annotation_orphans"], 1)
        other_project = annotate_inventory(inventory(3, project="other"))["projects"][0]["containers"][0]
        self.assertEqual(other_project["annotation_origin"], "none")
        self.assertIsNone(inventory(oneoff=True)["projects"][0]["containers"][0]["service_key"])

    def test_versions_reject_stale_editor_even_after_reset(self):
        save_annotation("project", "compose:project", 0, annotation())
        with self.assertRaises(MetadataConflict):
            save_annotation("project", "compose:project", 0, annotation(notes="lost update"))
        save_annotation("project", "compose:project", 1, None)
        with self.assertRaises(MetadataConflict):
            save_annotation("project", "compose:project", 0, annotation())
        save_annotation("project", "compose:project", 2, annotation())

    def test_validation_limits_types_and_normalization(self):
        for changes in ({"category": []}, {"category": "invalid"}, {"retention": "delete_now"},
                        {"tags": "tag"}, {"tags": [1]}, {"tags": ["x"] * 21}, {"tags": ["x" * 41]},
                        {"tags": ["\n"]}, {"notes": "x" * 1001}, {"notes": None}, {"notes": "\x00"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_metadata(annotation(**changes))
        with self.assertRaises(ValueError):
            validate_metadata({**annotation(), "command": "forbidden"})
        self.assertEqual(validate_metadata(annotation(tags=[" x ", "x"]))["tags"], ["x"])
        with self.assertRaises(ValueError):
            save_annotation("project", "compose:project", True, annotation())

    def test_metadata_never_mutates_runtime_snapshot_and_orphans_are_retained(self):
        before = copy.deepcopy(self.snapshot)
        save_annotation("project", "compose:gone", 0, annotation())
        result = annotate_inventory(self.snapshot)
        self.assertEqual(result["annotation_orphans"], 1)
        self.assertEqual(self.snapshot, before)
        self.snapshot["meta"]["stale"] = True
        self.assertIsNone(annotate_inventory(self.snapshot)["annotation_orphans"])
        self.assertEqual(len(read_annotations()), 1)
        self.assertIn(("container", self.item["identity"]), valid_targets(self.snapshot))

    def test_api_auth_csrf_scope_validation_and_conflict(self):
        script = r'''
from unittest import mock
from app import app
from container_inventory import group_containers
from container_metadata import read_annotations
record = {'Id':'a'*64, 'Names':['/web'], 'Labels':{'com.docker.compose.project':'example', 'com.docker.compose.service':'web'}}
snapshot = group_containers([record])
snapshot['meta'] = {'has_snapshot':True,'partial':False,'expired':False}
client = app.test_client()
url = '/api/container-projects/annotations'
body = {'target_type':'project','target_key':'compose:example','revision':0,'metadata':{'category':'temporary','retention':'review','tags':['test'],'notes':'fixture'}}
assert client.post(url,json=body).status_code == 302
with client.session_transaction() as session:
    session['logged_in'] = True
    session['_csrf_token'] = 'fixture-csrf'
headers = {'X-CSRF-Token':'fixture-csrf'}
assert client.post(url,json=body).status_code == 403
assert client.delete(url,json=body).status_code == 403
with mock.patch('app.container_inventory_cache.get',return_value=snapshot):
    assert client.post(url,json={**body,'command':'no'},headers=headers).status_code == 400
    assert client.post(url,json={**body,'metadata':None},headers=headers).status_code == 400
    assert client.post(url,json={**body,'target_key':'missing'},headers=headers).status_code == 404
    assert client.post(url,json={**body,'metadata':{'notes':'x'*20000}},headers=headers).status_code == 413
    response = client.post(url,json=body,headers=headers)
    assert response.status_code == 200
    assert response.get_json()['projects'][0]['containers'][0]['annotation']['category'] == 'temporary'
    assert client.post(url,json=body,headers=headers).status_code == 409
    page = client.get('/docker')
    assert page.status_code == 200 and b'docker-annotation-dialog' in page.data
    assert all(field in page.data for field in (b'name="category"', b'name="retention"', b'name="tags"'))
    reset = {k:v for k,v in body.items() if k != 'metadata'}
    reset['revision'] = 1
    assert client.delete(url,json=reset,headers=headers).status_code == 200
    assert client.get('/api/docker/board').get_json()['projects'][0]['annotation']['category'] == 'unclassified'
    snapshot['meta']['expired'] = True
    assert client.post(url,json=body,headers=headers).status_code == 503
assert len(read_annotations()) == 1
print('annotation API checks passed')
'''
        env = os.environ.copy()
        env.update(EYES_DB_PATH=os.path.join(self.temp.name, "api.db"), EYES_ENABLE_SCHEDULED_CHECKS="0",
                   EYES_SECRET_KEY="test-annotation-secret", EYES_WEB_PASSWORD="test-password")
        process = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
