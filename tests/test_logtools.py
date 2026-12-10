import importlib
import sys


def test_logtools_imports_when_stderr_is_none(monkeypatch):
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdout", None)
    sys.modules.pop("libs.logtools", None)

    module = importlib.import_module("libs.logtools")

    assert module.CONSOLE_LOG_SINK is None


def test_logtools_falls_back_to_stdout_when_stderr_is_none(monkeypatch):
    class FakeStdout:
        def write(self, text):
            return len(text)

        def flush(self):
            return None

    fake_stdout = FakeStdout()
    monkeypatch.setattr(sys, "stderr", None)
    monkeypatch.setattr(sys, "stdout", fake_stdout)
    sys.modules.pop("libs.logtools", None)

    module = importlib.import_module("libs.logtools")

    assert module.CONSOLE_LOG_SINK is fake_stdout


def test_logtools_uses_stderr_when_available(monkeypatch):
    class FakeStderr:
        def write(self, text):
            return len(text)

        def flush(self):
            return None

    fake_stderr = FakeStderr()
    monkeypatch.setattr(sys, "stderr", fake_stderr)
    sys.modules.pop("libs.logtools", None)

    module = importlib.import_module("libs.logtools")

    assert module.CONSOLE_LOG_SINK is fake_stderr
