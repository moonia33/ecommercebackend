# Import endpoint modules for router registration side-effects.
from . import (
    activities,  # noqa: F401
    back_in_stock,  # noqa: F401
    legacy,  # noqa: F401
    products,  # noqa: F401
    recently_viewed,  # noqa: F401
    sitemap,  # noqa: F401
    taxonomy,  # noqa: F401
)
from .shared import *
from .shared import router  # noqa: F401

__all__ = [n for n in dir() if not n.startswith("__")]
