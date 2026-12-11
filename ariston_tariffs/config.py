"""Read config.toml (see config.example.toml)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .tariff import TariffConfig, parse_hhmm

DEFAULT_PATH = Path(os.environ.get("ARISTON_TARIFFS_CONFIG", "config.toml"))


@dataclass
class Config:
    username: str = ""
    password: str = ""
    gateway: Optional[str] = None
    database: str = "ariston.db"
    # 20 = central heating electricity, 21 = hot water electricity
    kinds: list[int] = field(default_factory=lambda: [20, 21])
    block_hours: int = 2
    block_phase: int = 0
    tariff: TariffConfig = field(default_factory=TariffConfig)
    web_host: str = "127.0.0.1"
    web_port: int = 8080
    fetch_minute: int = 40


def load(path: Path = DEFAULT_PATH) -> Config:
    data = {}
    if path.exists():
        with open(path, "rb") as handle:
            data = tomllib.load(handle)

    account = data.get("ariston", {})
    tariff = data.get("tariff", {})
    web = data.get("web", {})
    blocks = data.get("blocks", {})

    windows = [
        (parse_hhmm(start), parse_hhmm(end))
        for start, end in tariff.get("cheap", [["22:00", "06:00"]])
    ]

    collector = data.get("collector", {})
    fetch_minute = int(collector.get("minute", 40))
    if not 0 <= fetch_minute <= 59:
        raise ValueError(f"[collector] minute must be between 0 and 59, not {fetch_minute}")
    env = os.environ.get

    return Config(
        username=env("ARISTON_USERNAME", account.get("username", "")),
        password=env("ARISTON_PASSWORD", account.get("password", "")),
        gateway=env("ARISTON_GATEWAY") or account.get("gateway") or None,
        database=env("ARISTON_TARIFFS_DATABASE") or data.get("database", "ariston.db"),
        kinds=list(blocks.get("kinds", [20, 21])),
        block_hours=int(blocks.get("hours", 2)),
        block_phase=int(blocks.get("phase", 0)),
        tariff=TariffConfig(
            timezone=tariff.get("timezone", "Europe/Belgrade"),
            cheap_windows=windows,
            price_cheap=tariff.get("price_cheap"),
            price_expensive=tariff.get("price_expensive"),
        ),
        web_host=env("ARISTON_TARIFFS_HOST") or web.get("host", "127.0.0.1"),
        web_port=int(env("ARISTON_TARIFFS_PORT") or web.get("port", 8080)),
        fetch_minute=fetch_minute,
    )
