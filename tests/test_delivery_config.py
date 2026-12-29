"""交付链路文本静态核对（review.md RB-03 / RB-04、RN-02、BAC-27）。

只在任务工作区根目录存在 Dockerfile / Jenkinsfile 时执行；镜像构建阶段
（工作区布局不同）自动跳过，不影响 Dockerfile 的 ``RUN unittest``。
本文件是文本级契约核对，**不是** docker build / kubectl apply / Jenkins 执行证据。
"""

import unittest
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]
DOCKERFILE = WORKSPACE / "Dockerfile"
JENKINSFILE = WORKSPACE / "Jenkinsfile"
DOCKERIGNORE = WORKSPACE / ".dockerignore"

HAS_DELIVERY_FILES = DOCKERFILE.is_file() and JENKINSFILE.is_file()


@unittest.skipUnless(HAS_DELIVERY_FILES, "工作区级交付文件不存在（镜像构建阶段）：跳过文本核对")
class DeliveryConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dockerfile = DOCKERFILE.read_text(encoding="utf-8")
        cls.jenkinsfile = JENKINSFILE.read_text(encoding="utf-8")

    def test_backend_container_port_is_8080_and_frontend_port_is_not_reused(self):
        self.assertIn("ENV PYTHONPATH=/app/src", self.dockerfile)
        self.assertIn("CONTAINER_PORT=8080", self.dockerfile)
        self.assertIn("EXPOSE 8080", self.dockerfile)
        self.assertNotIn("EXPOSE 80\n", self.dockerfile)

    def test_required_parameters_have_non_empty_safe_defaults(self):
        self.assertIn("string(name: 'SERVICE_NAME', defaultValue: 'carsell-backend'", self.jenkinsfile)
        self.assertIn("string(name: 'NAMESPACE', defaultValue: 'carsell'", self.jenkinsfile)
        self.assertIn("string(name: 'CONTAINER_PORT', defaultValue: '8080'", self.jenkinsfile)

    def test_pipeline_validates_parameters_before_deploy(self):
        self.assertIn("error ", self.jenkinsfile)
        self.assertIn("CONTAINER_PORT", self.jenkinsfile.split("stage('Deploy')")[0])
        self.assertIn("ENV_NAME", self.jenkinsfile.split("stage('Deploy')")[0])

    def test_backend_workload_is_separate_from_frontend(self):
        self.assertIn("params.SERVICE_NAME == 'carsell'", self.jenkinsfile)
        self.assertIn("carsell-backend", self.jenkinsfile)

    def test_deployment_declares_container_port(self):
        self.assertIn("containerPort", self.jenkinsfile)
        self.assertIn('--target-port="$CONTAINER_PORT"', self.jenkinsfile)

    def test_dockerignore_whitelist_excludes_private_and_cache_dirs(self):
        self.assertTrue(DOCKERIGNORE.is_file())
        text = DOCKERIGNORE.read_text(encoding="utf-8")
        for pattern in ("*", "!Dockerfile", "!carsell_app/src", "!carsell_app/tests",
                        "!carsell/src/carsell", "__pycache__/", "*.pyc"):
            self.assertIn(pattern, text, pattern)

    def test_dockerfile_copy_sources_exist_in_workspace(self):
        for relative in ("carsell_app/src", "carsell_app/tests", "carsell/src/carsell"):
            self.assertTrue((WORKSPACE / relative).is_dir(), relative)


if __name__ == "__main__":
    unittest.main()
