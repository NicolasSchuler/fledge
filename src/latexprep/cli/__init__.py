"""Command-line interface, terminal rendering and report formatting for Fledge.

Re-exports the Click application, entry point and option metadata from
:mod:`latexprep.cli.app` so callers and console scripts can import
``latexprep.cli:main`` directly.
"""

from __future__ import annotations

from .app import (
    ADVANCED_OPTIONS,
    COMMAND_ORDER,
    USAGE_EXIT_CODE,
    CommandOptions,
    cli,
    main,
    settings_suggestion,
)

__all__ = [
    "ADVANCED_OPTIONS",
    "COMMAND_ORDER",
    "USAGE_EXIT_CODE",
    "CommandOptions",
    "cli",
    "main",
    "settings_suggestion",
]
