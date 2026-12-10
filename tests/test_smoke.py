import sigbot
import sigbot.main


def test_package_imports():
    assert sigbot is not None
    assert callable(sigbot.main.run)
