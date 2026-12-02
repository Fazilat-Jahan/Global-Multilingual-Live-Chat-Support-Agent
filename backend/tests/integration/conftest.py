"""Integration-suite fixtures. The staff dashboard `world` fixture lives in
staff_world.py and is loaded as a plugin so test modules import only helpers."""

pytest_plugins = ["backend.tests.integration.staff_world"]
