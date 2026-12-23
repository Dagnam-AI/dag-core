"""Run against the BUILT wheel (scripts/check.sh installs it); never against the source tree."""

from dagnam_core import engine


def test_the_engine_reports_its_api() -> None:
    assert engine.ENGINE_API == 1
