import unittest
from unittest.mock import Mock

from deploy.shared_caddy import SharedCaddy, https_server, overlay


def route(domain, body="panel"):
    return {"match": [{"host": [domain]}], "terminal": True, "handle": [{"body": body}]}


def config(*routes):
    return {"apps": {"http": {"servers": {"srv0": {"listen": [":443"], "routes": list(routes)}}}}}


class RouteTests(unittest.TestCase):
    def test_change_and_remove_leave_live_site_in_place(self):
        first = route("one.test")
        second = route("two.test")
        live = route("blog.test", "live")
        pending = route("blog.test", "pending")
        start = config(live, first)
        _, result = overlay(start, config(pending, first), config(pending, second), "one.test", "two.test")
        self.assertEqual(start, config(live, first))
        self.assertEqual(result, config(live, second))
        _, result = overlay(result, config(pending, second), config(pending), "two.test", "")
        self.assertEqual(result, config(live))

    def test_refuse_matching_live_domain_wildcard_and_manually_changed_site(self):
        for existing in ("panel.example.org", "*.example.org"):
            with self.assertRaises(RuntimeError):
                overlay(config(route(existing)), config(), config(route("panel.example.org")), "", "panel.example.org")
        with self.assertRaises(RuntimeError):
            overlay(config(route("panel.test", "modified")), config(route("panel.test")), config(), "panel.test", "")

    def test_conditional_rollback_and_concurrent_change(self):
        proxy = SharedCaddy.__new__(SharedCaddy)
        proxy.previous = config(route("one.test"))
        proxy.next = config(route("two.test"), route("one.test"))
        proxy.route_path = "/config/apps/http/servers/srv0/routes"
        proxy.etag = "version"
        proxy.request = Mock(side_effect=[proxy.next, https_server(proxy.next)[1], None])
        proxy.reload(rollback=True)
        proxy.request.assert_called_with([route("one.test")], path=proxy.route_path, etag="version")
        proxy.request = Mock(side_effect=[proxy.previous, [route("unrelated.test")]])
        with self.assertRaises(RuntimeError):
            proxy.reload()
        self.assertEqual(proxy.request.call_count, 2)
