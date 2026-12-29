"""HTTP 单入口端到端场景：七类接口、错误响应、空端口回落与请求体上限。

对应 review.md RM-07（HTTP 层仅覆盖 BAPI-05 成功 / BAPI-01 拒绝）、
RN-01（空端口崩溃）、RN-04（无请求体上限）。临时端口仅绑 127.0.0.1，
不占用 80 / 8080，不触发任何 Jenkins 构建或部署。
"""

import json
import os
import socket
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from carsell_app import server
from carsell_app.server import make_handler
from carsell_app.service import BackendService

CONFIG = {"actors": {"a": {"capabilities": [
    "ingest", "submit", "read", "export", "backfill", "operate"], "scope": {}}}}

FACT = {"date": "2026-01", "model_sku_id": "SKU-1", "region_code": "CN",
        "channel_type": "dealer", "measure_type": "retail", "volume": 100}


class HttpEndToEndTests(unittest.TestCase):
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

    def request(self, body=None, actor="a", headers=None, path="/"):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        merged = {"X-Carsell-Actor": actor}
        merged.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, headers=merged)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_all_seven_interfaces_are_reachable_over_single_entry(self):
        payloads = {
            "BAPI-01": {"source_id": "source-a", "arrived_at": "2026-01-31T00:00:00Z",
                        "records": [FACT], "task_key": "fixture-http-1"},
            "BAPI-02": {"idempotency_key": "fixture-http-2"},
            "BAPI-03": {},
            "BAPI-04": dict(FACT, version_id="ver-unregistered"),
            "BAPI-05": {},
            "BAPI-06": {},
            "BAPI-07": {},
        }
        for interface, payload in payloads.items():
            with self.subTest(interface=interface):
                if interface == "BAPI-04":
                    # 关联版本不存在是明确的错误响应，不是静默 200 成功
                    status, body = self.request({"interface": interface, "payload": payload})
                    self.assertEqual(status, 400)
                    self.assertEqual(body["error"]["category"], "前置版本缺失")
                    self.assertTrue(body["error"]["reason"])
                    self.assertTrue(body["error"]["next_step"])
                else:
                    status, body = self.request({"interface": interface, "payload": payload})
                    self.assertEqual(status, 200)
                    self.assertEqual(body["interface"], interface)

    def test_error_responses_carry_category_reason_and_next_step(self):
        status, body = self.request({"interface": "BAPI-01", "payload": {}}, actor="nobody")
        self.assertEqual(status, 400)
        for field in ("category", "reason", "next_step", "missing_items"):
            self.assertIn(field, body["error"])
        self.assertEqual(body["error"]["category"], "权限拒绝")

    def test_empty_container_port_falls_back_to_8080(self):
        self.assertEqual(server.resolve_port(""), 8080)
        self.assertEqual(server.resolve_port("not-a-number"), 8080)
        self.assertEqual(server.resolve_port("18080"), 18080)
        with patch.dict(os.environ, {"CONTAINER_PORT": ""}):
            status, body = self.request()
            self.assertEqual(status, 200)
            self.assertEqual(body["port"], 8080)
            self.assertEqual(len(body["interfaces"]), 7)

    def raw_post(self, content_length):
        request = (b"POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Carsell-Actor: a\r\n"
                   b"Content-Length: " + content_length + b"\r\nConnection: close\r\n\r\n")
        with socket.create_connection(("127.0.0.1", self.server.server_address[1]),
                                      timeout=5) as sock:
            sock.sendall(request)
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", "replace")

    def test_oversized_body_is_rejected_with_413(self):
        # 只声明超长 Content-Length，不发送正文；服务必须在读取前拒绝
        raw = self.raw_post(str(server.MAX_BODY_BYTES + 1).encode("ascii"))
        self.assertIn("413", raw)
        self.assertIn("参数/口径校验拒绝", raw)

    def test_invalid_content_length_is_parameter_error(self):
        raw = self.raw_post(b"abc")
        self.assertIn("400", raw)
        self.assertIn("参数/口径校验拒绝", raw)


if __name__ == "__main__":
    unittest.main()
