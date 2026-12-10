import json
import threading
import unittest
from unittest import mock

from container_inventory import ContainerInventoryCache, collect_container_projects, group_containers, _read_container_page


def container(number=1, project="project", service="web", state="running", **extra):
    return {
        "Id": f"{number:064x}", "Names": [f"/app-{number}"], "Image": "example/web:latest",
        "State": state, "Status": "Up 2 hours (healthy)",
        "Labels": {"com.docker.compose.project": project, "com.docker.compose.service": service},
        **extra,
    }


class ContainerGroupingTests(unittest.TestCase):
    def test_compose_groups_components_without_merging_environments(self):
        data = group_containers([container(), container(2, service="db"), container(3, project="project-dev")])
        self.assertEqual(data["summary"]["total"], 3)
        self.assertEqual(data["summary"]["projects"], 2)
        self.assertEqual(data["projects"][0]["summary"]["total"], 2)
        self.assertEqual({x["service"] for x in data["projects"][0]["containers"]}, {"web", "db"})

    def test_swarm_and_unlabeled_are_distinct_even_if_names_match(self):
        data = group_containers([
            container(1), container(2, Labels={"com.docker.stack.namespace": "project", "com.docker.swarm.service.name": "project_web"}),
            container(3, Names=["/project-db"], Labels={}),
            container(4, Names=["/project-web"], Labels={}),
        ])
        self.assertEqual(data["summary"]["projects"], 2)
        self.assertEqual(data["summary"]["unassigned"], 2)
        self.assertEqual(data["projects"][-1]["source"], "unassigned")
        self.assertEqual(data["projects"][-1]["summary"]["total"], 2)

    def test_states_health_and_name_hints_are_separate(self):
        data = group_containers([
            container(1, Status="Up 4 minutes (unhealthy)"),
            container(2, state="exited", Status="Exited (0) 2 days ago"),
            container(3, state="created", Status="Created", Names=["/app-smoke-1"], Labels={"com.docker.compose.oneoff": "True"}),
            container(4, state="running", Status="Up 1 minute (health: starting)"),
        ])
        self.assertEqual(data["summary"], {"total": 4, "projects": 1, "running": 2, "inactive": 2,
                                          "created": 1, "unhealthy": 1, "one_off": 1, "test_hint": 1, "unassigned": 1})
        self.assertEqual(data["projects"][0]["containers"][-1]["health"], "starting")

    def test_allowlist_excludes_sensitive_docker_fields(self):
        record = container(Command="SECRET_COMMAND", Env=["SECRET_ENV"], Mounts=[{"Source": "SECRET_MOUNT"}])
        record["Labels"]["private"] = "SECRET_LABEL"
        record["Status"] = "SECRET_STATUS"
        encoded = json.dumps(group_containers([record]))
        self.assertNotIn("SECRET", encoded)
        self.assertNotIn("Command", encoded)
        self.assertNotIn("Labels", encoded)

    def test_unexpected_image_userinfo_is_redacted(self):
        data = group_containers([container(Image="https://user:secret@registry/image")])
        self.assertNotIn("secret", json.dumps(data))

    def test_no_health_is_not_treated_as_healthy(self):
        item = group_containers([container(Status="Up 1 day")])["projects"][0]["containers"][0]
        self.assertIsNone(item["health"])
        self.assertEqual(item["state"], "running")

    def test_duplicate_id_does_not_inflate_count(self):
        self.assertEqual(group_containers([container(), container()])["summary"]["total"], 1)

    def test_empty_success_is_zero_but_invalid_payload_is_an_error(self):
        self.assertEqual(group_containers([])["summary"]["total"], 0)
        for value in ({"message": "denied"}, [None], [{"Id": "bad"}]):
            with self.assertRaises(ValueError):
                group_containers(value)


class DockerTransportTests(unittest.TestCase):
    def test_only_fixed_list_get_and_timeout_no_inspect(self):
        with mock.patch("container_inventory.socket.socket") as sock, mock.patch("container_inventory.http.client.HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read1.side_effect = [json.dumps([container()]).encode(), b""]
            result = collect_container_projects()
            self.assertEqual(result["summary"]["total"], 1)
            sock.return_value.connect.assert_called_once_with("/var/run/docker.sock")
            conn.return_value.request.assert_called_once_with("GET", "/containers/json?all=1&limit=25", headers={"Accept": "application/json"})
            self.assertGreaterEqual(sock.return_value.settimeout.call_count, 2)
            conn.return_value.close.assert_called_once()
            sock.return_value.close.assert_called_once()

    def test_non_success_and_oversize_fail_closed(self):
        with mock.patch("container_inventory.socket.socket"), mock.patch("container_inventory.http.client.HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 403
            with self.assertRaises(ValueError):
                collect_container_projects()
            response.status = 200
            response.read1.return_value = b"x" * 21
            with mock.patch("container_inventory.MAX_RESPONSE_BYTES", 20), self.assertRaises(ValueError):
                collect_container_projects()

    def test_timeout_closes_socket(self):
        with mock.patch("container_inventory.socket.socket") as sock:
            sock.return_value.connect.side_effect = TimeoutError()
            with self.assertRaises(TimeoutError):
                collect_container_projects()
            sock.return_value.close.assert_called_once()


class InventoryPaginationTests(unittest.TestCase):
    def test_pages_progressively_publish_then_complete(self):
        first = [container(number) for number in range(1, 26)]
        progress = mock.Mock()
        with mock.patch('container_inventory._read_container_page', side_effect=[first, [container(26)]]) as read:
            result = collect_container_projects(on_progress=progress)
        self.assertEqual(result['summary']['total'], 26)
        self.assertFalse(result['partial'])
        progress.assert_called_once()
        self.assertEqual(progress.call_args.args[0]['summary']['total'], 25)
        self.assertTrue(progress.call_args.args[0]['partial'])
        self.assertEqual(read.call_args_list[1].args[0], first[-1]['Id'])

    def test_partial_page_survives_failure_but_never_becomes_complete(self):
        first = [container(number) for number in range(1, 26)]
        cache = ContainerInventoryCache()
        with mock.patch('container_inventory._read_container_page', side_effect=[first, TimeoutError()]):
            cache.get()
            cache.wait_for_idle()
            snapshot = cache.get()
        self.assertEqual(snapshot['summary']['total'], 25)
        self.assertTrue(snapshot['meta']['partial'])
        self.assertTrue(snapshot['meta']['stale'])
        self.assertIsNotNone(snapshot['meta']['error'])

    def test_old_complete_snapshot_is_retained_while_new_pages_arrive(self):
        cache = ContainerInventoryCache(collector=lambda: group_containers([container()]))
        cache.get()
        cache.wait_for_idle()
        partial = group_containers([container(2)])
        partial['partial'] = True
        cache._publish_progress(partial)
        self.assertFalse(cache.get()['meta']['partial'])
        self.assertEqual(cache.get()['projects'][0]['containers'][0]['name'], 'app-1')

    def test_bad_cursor_repeated_page_or_global_deadline_are_bounded(self):
        with self.assertRaises(ValueError):
            _read_container_page('/containers/private/exec')
        first = [container(number) for number in range(1, 26)]
        with mock.patch('container_inventory._read_container_page', return_value=first), self.assertRaises(ValueError):
            collect_container_projects()
        with self.assertRaises(TimeoutError):
            collect_container_projects(max_duration=0)


class InventoryCacheTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.sample = group_containers([container()])

    def cache(self, collector):
        return ContainerInventoryCache(collector=collector, clock=lambda: self.now)

    def test_cold_start_single_flight_returns_without_waiting(self):
        ready = threading.Event()
        collector = mock.Mock(side_effect=lambda: (ready.wait(2), self.sample)[1])
        cache = self.cache(collector)
        try:
            first = cache.get()
            self.assertIsNone(first["summary"])
            self.assertTrue(first["meta"]["refreshing"])
            for _ in range(10):
                self.assertFalse(cache.get(force=True)["meta"]["has_snapshot"])
            self.assertEqual(collector.call_count, 1)
        finally:
            ready.set()
            self.assertTrue(cache.wait_for_idle())
        self.assertEqual(cache.get()["summary"]["total"], 1)

    def test_fresh_ttl_and_force_cooldown(self):
        collector = mock.Mock(return_value=self.sample)
        cache = self.cache(collector)
        cache.get()
        cache.wait_for_idle()
        cache.get(force=True)
        cache.wait_for_idle()
        self.assertEqual(collector.call_count, 1)
        self.now = 16
        cache.get(force=True)
        cache.wait_for_idle()
        self.assertEqual(collector.call_count, 2)
        self.now = 60
        cache.get()
        self.assertEqual(collector.call_count, 2)
        self.now = 62
        cache.get()
        cache.wait_for_idle()
        self.assertEqual(collector.call_count, 3)

    def test_error_is_generic_and_never_replaces_last_snapshot_with_zero(self):
        collector = mock.Mock(side_effect=[self.sample, RuntimeError("PRIVATE_COMMAND")])
        cache = self.cache(collector)
        cache.get()
        cache.wait_for_idle()
        checked_at = cache.get()["meta"]["checked_at"]
        self.now = 301
        cache.get()
        cache.wait_for_idle()
        result = cache.get()
        self.assertEqual(result["summary"]["total"], 1)
        self.assertEqual(result["meta"]["checked_at"], checked_at)
        self.assertTrue(result["meta"]["stale"])
        self.assertTrue(result["meta"]["expired"])
        self.assertNotIn("PRIVATE_COMMAND", json.dumps(result))
        self.assertEqual(collector.call_count, 2)

    def test_initial_failure_is_unknown_not_empty(self):
        cache = self.cache(mock.Mock(side_effect=TimeoutError()))
        cache.get()
        cache.wait_for_idle()
        result = cache.get()
        self.assertIsNone(result["summary"])
        self.assertFalse(result["meta"]["has_snapshot"])
        self.assertIsNotNone(result["meta"]["error"])

    def test_returned_snapshot_is_not_mutable_cache_state(self):
        cache = self.cache(lambda: self.sample)
        cache.get()
        cache.wait_for_idle()
        result = cache.get()
        result["projects"].clear()
        self.assertEqual(len(cache.get()["projects"]), 1)


if __name__ == "__main__":
    unittest.main()
