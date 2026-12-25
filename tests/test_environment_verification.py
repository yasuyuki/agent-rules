import importlib.util
from pathlib import Path
import unittest


def load(name):
    spec = importlib.util.spec_from_file_location("environment_" + name,
        Path(__file__).parents[1] / "skills/verify-agent-environment/scripts" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DetectorTest(load("test_verify").DetectorTest):
    pass


class ExecutionStopDetectorTest(load("test_verify_execution_stop").ExecutionStopDetectorTest):
    pass


if __name__ == "__main__":
    unittest.main()
