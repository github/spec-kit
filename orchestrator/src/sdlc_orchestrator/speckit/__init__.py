"""Spec Kit adapter: drives Spec Kit only through its CLI, files and step packages."""

from .adapter import SUPPORTED_SPECKIT, SpecKitAdapter

__all__ = ["SUPPORTED_SPECKIT", "SpecKitAdapter"]
