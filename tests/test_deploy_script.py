import unittest
from pathlib import Path


class DeployScriptTests(unittest.TestCase):
    def test_deploy_targets_the_release_used_by_launchd(self):
        script = (Path(__file__).parents[1] / "scripts" / "deploy_from_checkout.sh").read_text()

        self.assertIn('scripts/deploy_release.sh', script)
        release_script = (Path(__file__).parents[1] / "scripts" / "deploy_release.sh").read_text()
        self.assertIn('mv -h "$install_dir/current.next" "$install_dir/current"', release_script)
        self.assertIn('"$install_dir/current/.venv/bin/slipbot-healthcheck"', release_script)


if __name__ == "__main__":
    unittest.main()
