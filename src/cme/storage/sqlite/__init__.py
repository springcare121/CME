"""SQLite implementation of CME storage (spec section 10.1).

Standard, unencrypted SQLite. The database file is NOT an encrypted
file; encryption is explicitly out of MVP scope.
"""

from cme.storage.sqlite.database import Database

__all__ = ["Database"]
