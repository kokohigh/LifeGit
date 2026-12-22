"""LifeGit local storage API. Not an assistant authorization boundary."""

from .store import Conflict, Store, StoreError

__all__ = ["Conflict", "Store", "StoreError"]
