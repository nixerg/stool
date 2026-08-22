"""Shared test setup.

The suite runs Qt headless: the offscreen platform keeps real windows from
opening on contributor machines and CI. QApplication reads the variable when
it is first created, and conftest is imported before any test module, so this
is the one place that owns it.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
