import plistlib
import unittest

class ServiceTest(unittest.TestCase):
    def test_launchd_plist_and_systemd_unit(self):
        from agentpager import service

        from .helpers import temp_home

        temp_home()
        p = plistlib.loads(service.launchd_plist())
        self.assertEqual(p["Label"], "com.agentpager.daemon")
        self.assertEqual(p["ProgramArguments"][-1], "daemon")
        self.assertTrue(p["KeepAlive"])
        self.assertIn("PATH", p["EnvironmentVariables"])
        unit = service.systemd_unit()
        self.assertIn("Restart=always", unit)
        self.assertIn(" daemon", unit)
