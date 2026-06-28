"""Loader for the deep-dive county configuration (data/counties.yaml)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

CONFIG_PATH = Path(__file__).resolve().parent.parent / "data" / "counties.yaml"


@lru_cache
def load_counties() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        return {}
    data = yaml.safe_load(CONFIG_PATH.read_text()) or {}
    return data.get("counties", {})


def get_county(name: str | None) -> dict[str, Any] | None:
    """Case-insensitive, substring-tolerant lookup of a configured county."""
    if not name:
        return None
    counties = load_counties()
    if name in counties:
        return counties[name]
    nl = name.lower().strip()
    for key, cfg in counties.items():
        if nl in key.lower() or key.lower() in nl:
            return cfg
    return None


def configured_county_names() -> list[str]:
    return list(load_counties().keys())
