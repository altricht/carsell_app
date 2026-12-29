"""HTTP 单入口烟测：七类接口分派、错误响应形状与服务级只读清单。

只启动本地临时端口的 ``ThreadingHTTPServer``，不触发任何 Jenkins 构建或部署。
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from carsell_app.server import make_handler
from carsell_app.service import BackendService

CONFIG = {"actors": {"a": {"capabilities": ["read", "ingest"], "scope": {}}}}


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                        make_handler(BackendService(config=CONFIG)))
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def request(self, path="/", body=None, actor="a"):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     headers={"X-Carsell-Actor": actor})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_get_root_returns_read_only_manifest(self):
        status, body = self.request("/")
        self.assertEqual(status, 200)
        self.assertEqual(len(body["interfaces"]), 7)
        self.assertFalse(any(i["write_to_downstream"] for i in body["interfaces"]))

    def test_post_dispatch_dictionary(self):
        status, body = self.request("/", {"interface": "BAPI-05", "payload": {}})
        self.assertEqual(status, 200)
        self.assertEqual(body["interface"], "BAPI-05")
        self.assertEqual(len(body["result"]["measure_types"]), 6)
        self.assertTrue(body["result"]["read_only"])

    def test_unknown_interface_gives_error_category_reason_and_next_step(self):
        status, body = self.request("/", {"interface": "BAPI-99"})
        self.assertEqual(status, 400)
        error = body["error"]
        self.assertEqual(error["category"], "参数/口径校验拒绝")
        self.assertTrue(error["reason"])
        self.assertTrue(error["next_step"])

    def test_permission_denial_is_returned_without_credentials(self):
        status, body = self.request(
            "/", {"interface": "BAPI-01", "payload": {"source_id": "s",
                                                       "arrived_at": "t", "records": []}},
            actor="nobody")
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["category"], "权限拒绝")
        self.assertIn("待回填", body["error"]["reason"])

    def test_unknown_path_is_rejected(self):
        status, body = self.request("/api/unknown", {"interface": "BAPI-05"})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["category"], "参数/口径校验拒绝")

    def test_invalid_json_is_parameter_error(self):
        req = urllib.request.Request(self.base + "/", data=b"not-json",
                                     headers={"X-Carsell-Actor": "a"})
        try:
            urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as exc:
            body = json.loads(exc.read())
            self.assertEqual(exc.code, 400)
            self.assertEqual(body["error"]["category"], "参数/口径校验拒绝")


if __name__ == "__main__":
    unittest.main()
