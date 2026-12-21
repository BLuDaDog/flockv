# SPDX-License-Identifier: Apache-2.0
"""Database Substrate for FlockV OS."""

from __future__ import annotations

import json
import os
from typing import Any, Optional

from sdk.interfaces.database import AbstractDatabaseDriver
from substrate.database.drivers.postgres_driver import PostgresDriver
from substrate.database.drivers.sqlite_driver import SqliteDriver


def get_database_config() -> dict[str, Any]:
    """Load configuration dictionary from config.json."""
    config_path = os.path.join(os.path.dirname(__file__), "config.json")
    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "active_driver": "sqlite",
        "drivers": {
            "sqlite": {
                "class": "substrate.database.drivers.sqlite_driver.SqliteDriver",
                "db_path": "/flockvos/data/database/flock.db",
            }
        },
    }


def create_database_driver(driver_name: Optional[str] = None) -> AbstractDatabaseDriver:
    """Instantiate the active database driver as configured."""
    cfg = get_database_config()
    active = driver_name or cfg.get("active_driver", "sqlite")
    drivers = cfg.get("drivers", {})
    driver_info = drivers.get(active, {})

    if active == "sqlite":
        db_path = driver_info.get("db_path", "/flockvos/data/database/flock.db")
        return SqliteDriver(db_path=db_path)
    elif active == "postgres":
        dsn = os.environ.get("FLOCK_DATABASE_URL", driver_info.get("dsn"))
        min_pool_size = driver_info.get("min_pool_size", 2)
        max_pool_size = driver_info.get("max_pool_size", 10)
        return PostgresDriver(dsn=dsn, min_pool_size=min_pool_size, max_pool_size=max_pool_size)
    else:
        raise ValueError(f"Unknown database driver: {active}")


__all__ = [
    "SqliteDriver",
    "PostgresDriver",
    "create_database_driver",
    "get_database_config",
]
