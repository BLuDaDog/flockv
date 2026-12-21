# SPDX-License-Identifier: Apache-2.0
"""
State Driver Contract Interface for Flock OS.

Defines AbstractStateDriver, the pure Python ABC for ephemeral key-value (EKV)
state operations including strings, hashes, sets, and lists.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional


class AbstractStateDriver(ABC):
    """
    Abstract base class governing ephemeral key-value state drivers.

    Provides atomic operations across string, hash, set, and list primitives
    without exposing underlying vendor-specific storage clients.
    """

    @abstractmethod
    async def get(self, key: str) -> Optional[str]:
        """
        Retrieve value by key.

        Args:
            key: The storage key to look up.

        Returns:
            The stored string value, or None if the key does not exist.
        """
        ...

    @abstractmethod
    async def set(
        self,
        key: str,
        value: str,
        *,
        ex: Optional[int] = None,
        nx: bool = False,
    ) -> bool:
        """
        Set a key-value pair with optional expiration and existence constraints.

        Args:
            key: The storage key to set.
            value: The string value to store.
            ex: Optional time-to-live expiration in seconds.
            nx: If True, only set the key if it does not already exist.

        Returns:
            True if the key was successfully set, False otherwise.
        """
        ...

    @abstractmethod
    async def del_key(self, key: str) -> bool:
        """
        Delete a single key from storage.

        Args:
            key: The storage key to delete.

        Returns:
            True if the key was deleted, False if the key did not exist.
        """
        ...

    @abstractmethod
    async def expire(self, key: str, seconds: int) -> bool:
        """
        Set an expiration timeout on an existing key.

        Args:
            key: The storage key.
            seconds: Expiration TTL in seconds.

        Returns:
            True if the timeout was set, False if the key does not exist.
        """
        ...

    @abstractmethod
    async def exists(self, key: str) -> bool:
        """
        Check if a key exists in storage.

        Args:
            key: The storage key to inspect.

        Returns:
            True if the key exists, False otherwise.
        """
        ...

    @abstractmethod
    async def keys(self, pattern: str) -> list[str]:
        """
        Find all keys matching a glob pattern.

        Args:
            pattern: Glob matching pattern (e.g., 'prefix:*').

        Returns:
            List of matching keys.
        """
        ...

    @abstractmethod
    async def incr(self, key: str, amount: int = 1) -> int:
        """
        Increment the integer value of a key by the given amount.

        Args:
            key: The storage key.
            amount: The amount to increment by (default 1).

        Returns:
            The value of the key after the increment.
        """
        ...

    async def decr(self, key: str, amount: int = 1) -> int:
        """
        Atomically decrement the integer value of a key.

        Args:
            key: The storage key.
            amount: Decrement step (default 1).

        Returns:
            The value of the key after the decrement.
        """
        return await self.incr(key, -int(amount))

    async def decr_floor(self, key: str, floor: int = 0) -> int:
        """
        Atomically decrement by 1 and clamp at floor (deleting key if <= floor).
        """
        val = await self.decr(key, 1)
        if val <= int(floor):
            try:
                await self.del_key(key)
            except Exception:
                pass
            return int(floor)
        return val

    @abstractmethod
    async def ttl(self, key: str) -> int:
        """
        Retrieve remaining time-to-live of a key in seconds.

        Args:
            key: The storage key.

        Returns:
            Remaining TTL in seconds, -1 if no TTL is set, or -2 if key does not exist.
        """
        ...

    @abstractmethod
    async def sadd(self, key: str, *members: str) -> int:
        """
        Add one or more members to a set.

        Args:
            key: The set storage key.
            *members: Elements to add to the set.

        Returns:
            Number of newly added elements.
        """
        ...

    @abstractmethod
    async def srem(self, key: str, *members: str) -> int:
        """
        Remove one or more members from a set.

        Args:
            key: The set storage key.
            *members: Elements to remove from the set.

        Returns:
            Number of elements removed from the set.
        """
        ...

    @abstractmethod
    async def smembers(self, key: str) -> set[str]:
        """
        Retrieve all members of a set.

        Args:
            key: The set storage key.

        Returns:
            Set containing all members.
        """
        ...

    @abstractmethod
    async def sismember(self, key: str, member: str) -> bool:
        """
        Determine if a given value is a member of a set.

        Args:
            key: The set storage key.
            member: The element to check.

        Returns:
            True if the member belongs to the set, False otherwise.
        """
        ...

    @abstractmethod
    async def hget(self, key: str, field: str) -> Optional[str]:
        """
        Retrieve the value of a hash field.

        Args:
            key: The hash storage key.
            field: Field name within the hash.

        Returns:
            String value of the field, or None if field or key does not exist.
        """
        ...

    @abstractmethod
    async def hset(self, key: str, field: str, value: str) -> bool:
        """
        Set the value of a hash field.

        Args:
            key: The hash storage key.
            field: Field name within the hash.
            value: String value to store.

        Returns:
            True if field was newly created or updated.
        """
        ...

    @abstractmethod
    async def hgetall(self, key: str) -> dict[str, str]:
        """
        Retrieve all fields and values of a hash.

        Args:
            key: The hash storage key.

        Returns:
            Dictionary containing all field-value pairs in the hash.
        """
        ...

    @abstractmethod
    async def hdel(self, key: str, *fields: str) -> int:
        """
        Delete one or more hash fields.

        Args:
            key: The hash storage key.
            *fields: Field names to delete.

        Returns:
            Number of fields that were removed from the hash.
        """
        ...

    @abstractmethod
    async def lpush(self, key: str, *values: str) -> int:
        """
        Prepend one or multiple values to a list.

        Args:
            key: The list storage key.
            *values: Values to prepend to the list head.

        Returns:
            Length of the list after the push operation.
        """
        ...

    @abstractmethod
    async def rpush(self, key: str, *values: str) -> int:
        """
        Append one or multiple values to a list.

        Args:
            key: The list storage key.
            *values: Values to append to the list tail.

        Returns:
            Length of the list after the push operation.
        """
        ...

    @abstractmethod
    async def lrange(self, key: str, start: int, stop: int) -> list[str]:
        """
        Retrieve a range of elements from a list.

        Args:
            key: The list storage key.
            start: Zero-based start offset (inclusive).
            stop: Zero-based stop offset (inclusive).

        Returns:
            List of elements within the specified range.
        """
        ...

    @abstractmethod
    async def ltrim(self, key: str, start: int, stop: int) -> bool:
        """
        Trim a list to the specified range.

        Args:
            key: The list storage key.
            start: Zero-based start offset (inclusive).
            stop: Zero-based stop offset (inclusive).

        Returns:
            True if the operation succeeded.
        """
        ...

    @abstractmethod
    async def llen(self, key: str) -> int:
        """
        Retrieve the length of a list.

        Args:
            key: The list storage key.

        Returns:
            Number of elements in the list.
        """
        ...

    @abstractmethod
    async def lset(self, key: str, index: int, value: str) -> bool:
        """
        Set the value of an element in a list by its index.

        Args:
            key: The list storage key.
            index: Zero-based index to overwrite.
            value: New string value.

        Returns:
            True if the element was successfully updated.
        """
        ...

    @abstractmethod
    async def close(self) -> None:
        """Close the driver and release underlying connections."""
        ...
