from __future__ import annotations

import json
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ComposeContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        result = subprocess.run(
            [
                "docker",
                "compose",
                "--env-file",
                str(ROOT / "env" / "monitoring.env.example"),
                "--file",
                str(ROOT / "compose.yaml"),
                "config",
                "--format",
                "json",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        cls.compose = json.loads(result.stdout)

    def test_standalone_project_only_contains_beszel(self) -> None:
        self.assertEqual(set(self.compose["services"]), {"beszel-hub", "beszel-agent"})
        self.assertEqual(self.compose["name"], "home-server-monitoring")

    def test_hub_is_loopback_only_and_auth_stays_enabled(self) -> None:
        hub = self.compose["services"]["beszel-hub"]
        self.assertEqual(
            hub["ports"],
            [
                {
                    "mode": "ingress",
                    "host_ip": "127.0.0.1",
                    "target": 8090,
                    "published": "8090",
                    "protocol": "tcp",
                }
            ],
        )
        self.assertEqual(hub["environment"]["DISABLE_PASSWORD_AUTH"], "false")
        self.assertEqual(hub["environment"]["DISABLE_SSH"], "true")
        self.assertEqual(hub["environment"]["CONTAINER_DETAILS"], "false")
        self.assertTrue(
            any(
                volume.get("source") == "/var/lib/home-server-monitoring/beszel/hub"
                and volume.get("target") == "/beszel_data"
                for volume in hub["volumes"]
            )
        )

    def test_agent_uses_outbound_websocket_and_no_docker_socket_or_smart_privilege(self) -> None:
        agent = self.compose["services"]["beszel-agent"]
        self.assertEqual(agent["network_mode"], "host")
        self.assertEqual(agent["environment"]["HUB_URL"], "http://127.0.0.1:8090")
        self.assertEqual(agent["environment"]["DISABLE_SSH"], "true")
        self.assertEqual(agent["environment"]["DOCKER_HOST"], "tcp://127.0.0.1:2375")
        self.assertEqual(agent["environment"]["SMART_DEVICES"], "/dev/nvme0:nvme,/dev/sda:sat")
        self.assertEqual(agent["environment"]["SMART_INTERVAL"], "10m")
        self.assertEqual(agent["environment"]["FILESYSTEM"], "/var/lib/beszel-agent")
        self.assertNotIn("ports", agent)
        self.assertEqual(agent["healthcheck"]["test"], ["CMD", "/agent", "health"])
        self.assertNotIn("cap_add", agent)
        self.assertNotIn("privileged", agent)
        self.assertNotIn("devices", agent)
        for volume in agent["volumes"]:
            if volume["source"] in {"/usr/bin/busybox", "/opt/home-server-monitoring/beszel-smartctl", "/var/lib/home-server-monitoring/beszel-smart"}:
                self.assertTrue(volume.get("read_only"), volume)
        volumes = json.dumps(agent["volumes"])
        self.assertEqual(
            {volume["source"] for volume in agent["volumes"]},
            {
                "/var/lib/home-server-monitoring/beszel/agent",
                "/sys",
                "/etc/hostname",
                "/etc/os-release",
                "/usr/bin/busybox",
                "/opt/home-server-monitoring/beszel-smartctl",
                "/var/lib/home-server-monitoring/beszel-smart",
            },
        )
        self.assertNotIn("docker.sock", volumes)
        self.assertNotIn("/mnt/", volumes)
        self.assertNotIn("/media/", volumes)
        self.assertNotIn("/srv/", volumes)
        self.assertNotIn('"source": "/"', volumes)
        self.assertTrue(
            all(
                "@sha256:" in service["image"]
                for service in self.compose["services"].values()
            )
        )


if __name__ == "__main__":
    unittest.main()
