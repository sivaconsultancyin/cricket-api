import os
import unittest
from unittest.mock import patch

import worker


class DedicatedWorkerEntrypointTests(unittest.TestCase):
    def test_worker_refuses_to_start_without_explicit_worker_flag(self):
        with patch.dict(os.environ, {"CRICKET_BACKGROUND_WORKER": "0"}):
            with self.assertRaisesRegex(SystemExit, "must be set to 1"):
                worker.main()


if __name__ == "__main__":
    unittest.main()
