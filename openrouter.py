"""
openrouter.py - backwards compatibility shim.

The real implementation is in providers/openrouter.py. This module re-exports
the OpenRouterProvider class so existing scripts, configs and tests that reference
the old location do not break.

Do not add logic here. All OpenRouter code lives in providers/openrouter.py.
"""

from providers.openrouter import OpenRouterProvider  # noqa: F401

__all__ = [
    "OpenRouterProvider",
]
