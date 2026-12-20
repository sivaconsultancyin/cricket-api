import importlib.util
from pathlib import Path
import unittest


class GunicornConfigTests(unittest.TestCase):
    def test_render_uses_bounded_threaded_worker_configuration(self):
        config_path = Path(__file__).resolve().parents[1] / "gunicorn.conf.py"
        spec = importlib.util.spec_from_file_location("render_gunicorn_config", config_path)
        config = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(config)

        self.assertEqual(config.worker_class, "gthread")
        self.assertEqual(config.workers, 1)
        self.assertEqual(config.threads, 4)
        self.assertEqual(config.timeout, 60)
        self.assertEqual(config.graceful_timeout, 30)
        self.assertEqual(config.keepalive, 5)


if __name__ == "__main__":
    unittest.main()
