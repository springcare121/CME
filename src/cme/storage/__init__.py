"""Persistence layer for CME.

The storage layer only persists and queries data; business rules live in
``cme.core.services``. Storage is decoupled from the core models so a
future encrypted store (e.g. SQLCipher) can replace it without changing
domain semantics (spec section 10.2).
"""
