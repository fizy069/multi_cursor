"""Helpers for assigning a stable visual identity to each connection.

Every connected user gets a ``userId``, a display ``label`` and a ``color`` so
that remote cursors are visually distinguishable on the client. The palette is
a fixed, high-contrast set; colors are handed out round-robin and wrap around
when exhausted.
"""

import itertools
import uuid

# A curated, visually distinct palette (no near-duplicates, all readable on a
# light background). Picked deterministically so two users rarely collide.
_PALETTE = [
    "#E6194B",  # red
    "#3CB44B",  # green
    "#4363D8",  # blue
    "#F58231",  # orange
    "#911EB4",  # purple
    "#42D4F4",  # cyan
    "#F032E6",  # magenta
    "#BFEF45",  # lime
    "#FABED4",  # pink
    "#469990",  # teal
    "#9A6324",  # brown
    "#800000",  # maroon
]

# Cycle indefinitely over the palette so we never run out of colors.
_color_cycle = itertools.cycle(_PALETTE)


def next_color() -> str:
    """Return the next color from the palette (wraps around)."""
    return next(_color_cycle)


def new_user_id() -> str:
    """Generate a short, unique, URL-safe user id."""
    return uuid.uuid4().hex[:12]


def default_label(user_id: str) -> str:
    """Build a friendly default label from a user id."""
    return f"User-{user_id[:4]}"
