"""Destination scaffolding — the `toadshade-to-X` contract.

Read a content tree, write what some other system imports. See `base.py` for
the shared reading half and `default_content.py` for the first destination,
Drupal Default Content.
"""

from .base import ContentIndex, Destination, Report, entity_kind, source_bundle

__all__ = ["ContentIndex", "Destination", "Report", "entity_kind", "source_bundle"]
