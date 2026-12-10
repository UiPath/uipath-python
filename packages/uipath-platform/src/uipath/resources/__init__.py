"""Typed handles for the resources a coded project declares in ``uipath_resources.py``.

Example:
    ```python
    from uipath.resources import resource

    class ProjectResources:
        invoice_threshold = resource.asset(
            name="InvoiceThreshold", folder_path="Finance/Shared", type="integer"
        )
        review = resource.queue(name="Review")
    ```

    Then, in the project's code::

        sdk.assets.retrieve(
            name=ProjectResources.invoice_threshold.name,
            folder_path=ProjectResources.invoice_threshold.folder_path,
        )

The ``uipath`` CLI (``uipath resources``) edits the file and derives the
project's ``bindings.json`` from it.
"""

from ._handles import (
    ASSET_TYPES,
    BUCKET_TYPES,
    CONNECTION_KIND,
    ENTITY_KIND,
    GENERIC_KINDS,
    KIND_METHODS,
    METHOD_BY_KIND,
    RESOURCE_KINDS,
    SKILL_BUNDLE_KIND,
    TYPED_KINDS,
    ConnectionHandle,
    EntityHandle,
    Handle,
    ResourceFactory,
    ResourceHandle,
    SkillBundleHandle,
    binding_key,
    normalize_folder_path,
    resource,
)

__all__ = [
    "ASSET_TYPES",
    "BUCKET_TYPES",
    "CONNECTION_KIND",
    "ENTITY_KIND",
    "GENERIC_KINDS",
    "KIND_METHODS",
    "METHOD_BY_KIND",
    "RESOURCE_KINDS",
    "SKILL_BUNDLE_KIND",
    "TYPED_KINDS",
    "ConnectionHandle",
    "EntityHandle",
    "Handle",
    "ResourceFactory",
    "ResourceHandle",
    "SkillBundleHandle",
    "binding_key",
    "normalize_folder_path",
    "resource",
]
