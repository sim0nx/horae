"""Filesystem locations relative to the project root."""

import pathlib

# backend/paths.py -> project root
BASE_PATH = pathlib.Path(__file__).resolve().parents[1]
