"""后端 HTTP 入口（实现层最小载体，不锁定 Web 服务器选型：BIV-09 / AD-1）。

* 单入口 ``POST /`` 按 ``interface`` 分派既有七类接口；``GET /`` 仅返回
  服务级只读清单（health / capabilities），不是业务端点、不返回业务数值。
* 监听端口由 ``CONTAINER_PORT`` 注入，默认 8080（人工补充上下文：前端 80 / 后端 8080）。
* 权限配置可从 ``CARSELL_PERMISSION_CONFIG``（JSON）在**运行时**注入；镜像内
  不含任何密钥、令牌、kubeconfig 或本地业务配置。
* 请求头只读取 ``X-Carsell-Actor`` 标识（非令牌），不记录 / 输出请求头内容。
"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .errors import ServiceError
from .interfaces import INTERFACES, dispatch
from .service import BackendService

# 技术性入口防护上限（1 MiB），不是业务阈值 / 精度 / 告警回填值（RN-04）
MAX_BODY_BYTES = 1 << 20
DEFAULT_PORT = 8080  # 后端 8080；前端 80（BAC-27、人工补充上下文）


def resolve_port(raw=None):
    """一次性解析端口；空 / 非法值回落到 8080 并给出不含敏感信息的告警（RN-01）。"""
    value = os.environ.get("CONTAINER_PORT", str(DEFAULT_PORT)) if raw is None else raw
    try:
        port = int(value)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
        print("carsell_app: CONTAINER_PORT 为空或非法，已回落到 8080", file=sys.stderr)
    if not 0 < port < 65536:
        port = DEFAULT_PORT
        print("carsell_app: CONTAINER_PORT 超出范围，已回落到 8080", file=sys.stderr)
    return port


def load_config():
    raw = os.environ.get("CARSELL_PERMISSION_CONFIG")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def make_handler(service):
    class Handler(BaseHTTPRequestHandler):
        server_version = "carsell_app/0.1"

        def log_message(self, fmt, *args):
            # 不输出请求头 / 请求体，避免泄露凭据或本地配置
            return

        def _send(self, status, body):
            data = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path != "/":
                self._send(404, {"error": {"category": "参数/口径校验拒绝",
                                           "reason": "仅提供服务级只读清单 /",
                                           "next_step": "核对七类接口清单", "missing_items": []}})
                return
            self._send(200, {"service": "carsell_app",
                             "port": resolve_port(),
                             "interfaces": list(INTERFACES),
                             "read_only_boundary": "无写向下游业务系统的端点"})

        def do_POST(self):
            if self.path != "/":
                self._send(404, {"error": {"category": "参数/口径校验拒绝",
                                           "reason": "仅提供既有七类接口的单入口 /",
                                           "next_step": "核对七类接口清单", "missing_items": []}})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except (TypeError, ValueError):
                self._send(400, ServiceError("参数/口径校验拒绝", "Content-Length 非法",
                                             "以合法的非负整数 Content-Length 重试").as_dict())
                return
            if length < 0 or length > MAX_BODY_BYTES:
                self._send(413, ServiceError(
                    "参数/口径校验拒绝", f"请求体超过 {MAX_BODY_BYTES} 字节上限",
                    "缩小请求体后重试；不读取超限正文。",
                ).as_dict())
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("请求体必须是 JSON 对象")
                actor = self.headers.get("X-Carsell-Actor")
                response = dispatch(service, body.get("interface"), body.get("payload"), actor)
                self._send(200, response)
            except ServiceError as exc:
                self._send(400, exc.as_dict())
            except (ValueError, TypeError) as exc:
                self._send(400, ServiceError("参数/口径校验拒绝", f"请求体解析失败：{exc}").as_dict())
            except Exception as exc:  # 不泄露堆栈 / 内部信息；只记录异常类型
                print(f"carsell_app: 未处理异常类型 {type(exc).__name__}", file=sys.stderr)
                self._send(500, ServiceError(
                    "任务执行失败", "服务内部错误，未返回任何推测值",
                    "查看服务日志并重试；结果不产生部分写入。",
                ).as_dict())

    return Handler


def main():
    host = os.environ.get("HOST", "0.0.0.0")
    port = resolve_port()
    server = ThreadingHTTPServer((host, port), make_handler(BackendService(config=load_config())))
    server.serve_forever()


if __name__ == "__main__":
    main()
