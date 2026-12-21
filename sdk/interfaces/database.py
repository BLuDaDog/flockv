# SPDX-License-Identifier: Apache-2.0
"""
Database Driver Contract Interface for Flock OS.

Defines AbstractDatabaseDriver, the pure Python ABC for Tier 2 relational
storage, transactional SQL execution, and user domain entity persistence.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional


class AbstractDatabaseDriver(ABC):
    """
    Abstract base class governing relational database drivers.

    Provides connection lifecycle management, parameterized query execution,
    transaction context acquisition, and scoped entity CRUD operations.
    """

    @abstractmethod
    async def connect(self) -> None:
        """Initialize the connection pool or database handle."""
        ...

    @abstractmethod
    async def close(self) -> None:
        """Close the database pool and release all connections."""
        ...

    @abstractmethod
    async def execute(self, query: str, params: Optional[list[Any]] = None) -> int:
        """
        Execute a modifying SQL statement (INSERT, UPDATE, DELETE).

        Args:
            query: Parameterized SQL statement.
            params: Optional list of query positional parameters.

        Returns:
            Number of rows affected.
        """
        ...

    @abstractmethod
    async def query(self, query: str, params: Optional[list[Any]] = None) -> list[dict[str, Any]]:
        """
        Execute a read query returning multiple rows.

        Args:
            query: Parameterized SQL statement.
            params: Optional list of query positional parameters.

        Returns:
            List of row records formatted as dictionaries.
        """
        ...

    @abstractmethod
    async def query_one(self, query: str, params: Optional[list[Any]] = None) -> Optional[dict[str, Any]]:
        """
        Execute a read query returning a single row.

        Args:
            query: Parameterized SQL statement.
            params: Optional list of query positional parameters.

        Returns:
            Single row record formatted as a dictionary, or None if no record matches.
        """
        ...

    @abstractmethod
    async def transaction(self) -> Any:
        """
        Acquire an asynchronous transaction context manager or connection.

        Returns:
            Async transaction context manager or transaction handle.
        """
        ...

    @abstractmethod
    async def get_entity(self, scope_type: str, scope_id: str, entity_key: str) -> Optional[dict[str, Any]]:
        """
        Retrieve a scoped user domain entity.

        Args:
            scope_type: Scope category (e.g., 'user', 'ecosystem', 'workflow').
            scope_id: Identifier for the entity scope.
            entity_key: Unique entity identifier within the scope.

        Returns:
            Entity dictionary payload, or None if not found.
        """
        ...

    @abstractmethod
    async def put_entity(
        self,
        scope_type: str,
        scope_id: str,
        entity_key: str,
        entity_value: dict[str, Any],
    ) -> bool:
        """
        Store or upsert a scoped user domain entity.

        Args:
            scope_type: Scope category (e.g., 'user', 'ecosystem', 'workflow').
            scope_id: Identifier for the entity scope.
            entity_key: Unique entity identifier within the scope.
            entity_value: Entity payload dictionary to persist.

        Returns:
            True if entity was successfully created or updated.
        """
        ...
