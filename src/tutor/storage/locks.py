"""Advisory lock keys. The two-key form gives each purpose its own namespace.

Postgres shares one lock space per database between the one-key (bigint) and the
two-key (int, int) forms, so a bare user id can never collide with a fixed lock.
"""

MIGRATIONS = 1
CHECKPOINT_SETUP = 2
CATALOG_IMPORT = 3
USER_NOTES_COMMIT = 4
USER_DECKS = 5

GLOBAL_KEY = 0
INT4_MASK = 0x7FFF_FFFF


def user_key(user_id: int) -> int:
    """Fold a bigint id into the int4 key slot. A rare collision only serialises two users."""
    return user_id & INT4_MASK
