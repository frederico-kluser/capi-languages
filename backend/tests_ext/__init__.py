"""Offline test suite for the english-project extension (``app.ext``).

It is deliberately separate from ``backend/tests`` so the upstream suite keeps
its own fixtures and dependencies.  Run it with::

    python -m pytest backend/tests_ext -o addopts="" -q
"""
