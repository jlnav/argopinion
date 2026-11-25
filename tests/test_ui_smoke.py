"""Lightweight UI smoke tests — no browser, no network."""

from types import SimpleNamespace


def test_create_app_registers_without_error():
    from argopinion.app import create_app

    create_app()


def test_pages_importable():
    from argopinion.ui import pages

    assert pages.connect and pages.harnesses and pages.models and pages.overview and pages.recommend


def test_format_helpers():
    from argopinion.ui.format import backend_label, human_context, money, status_label

    assert human_context(128000) == "128k"
    assert human_context(1_500_000) == "1.5M"
    assert human_context(None) == "—"
    assert money(None) == "—"
    assert money(1.5) == "$1.50"
    assert backend_label("argo") == "Argo"
    assert backend_label(None) == "Unknown"
    assert status_label(SimpleNamespace(reachable=True, authenticated=True)) == "connected"
    assert status_label(SimpleNamespace(reachable=True, authenticated=False)) == "auth needed"
    assert status_label(SimpleNamespace(reachable=False, authenticated=False)) == "unreachable"


def test_human_context_whole_millions():
    from argopinion.ui.format import human_context

    assert human_context(1_000_000) == "1M"
    assert human_context(2_000_000) == "2M"
    assert human_context(1_048_576) == "1M"


def test_shorten_collapses_and_truncates():
    from argopinion.ui.format import shorten

    assert shorten("a\n  b") == "a b"
    assert shorten("x" * 300, 20).endswith("…") and len(shorten("x" * 300, 20)) == 20
    assert shorten(None) == ""
