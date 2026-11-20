"""argopinion — ANL AI utility + guide.

Source of truth for available models/providers + one-click harness sync.
"""

try:
    from importlib.metadata import PackageNotFoundError, version
    try:
        __version__ = version("argopinion")
    except PackageNotFoundError:
        __version__ = "0.0.0.dev0"
except ImportError:
    __version__ = "0.0.0.dev0"

__all__ = ["__version__"]
