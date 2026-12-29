"""Tests for the typed resource handles a ``uipath_resources.py`` declares."""

import inspect
from typing import get_args

import pytest
from pydantic import ValidationError

from uipath.platform.common._bindings import (
    _KNOWN_RESOURCE_TYPES,
    VersionMode,
    VersionResourceOverwrite,
)
from uipath.resources import (
    KIND_METHODS,
    METHOD_BY_KIND,
    RESOURCE_KINDS,
    ConnectionHandle,
    EntityHandle,
    ResourceFactory,
    ResourceHandle,
    SkillBundleHandle,
    normalize_folder_path,
    resource,
)


def test_kinds_are_the_overwrite_kinds_the_sdk_knows() -> None:
    # A Version sub-binding sets its parent binding's version; nothing declares it.
    sub_binding_kinds = set(
        get_args(VersionResourceOverwrite.model_fields["resource_type"].annotation)
    )
    assert set(RESOURCE_KINDS) == _KNOWN_RESOURCE_TYPES - sub_binding_kinds
    assert len(RESOURCE_KINDS) == len(set(RESOURCE_KINDS))


def test_every_kind_has_one_factory_method_and_the_maps_agree() -> None:
    methods = {
        name
        for name, member in inspect.getmembers(ResourceFactory, inspect.isfunction)
        if not name.startswith("_")
    }
    assert methods == set(KIND_METHODS)
    assert set(KIND_METHODS.values()) == set(RESOURCE_KINDS)
    assert {kind: method for method, kind in KIND_METHODS.items()} == METHOD_BY_KIND


def test_factory_methods_take_keywords_only() -> None:
    for name in KIND_METHODS:
        signature = inspect.signature(getattr(ResourceFactory, name))
        for parameter in list(signature.parameters.values())[1:]:
            assert parameter.kind is inspect.Parameter.KEYWORD_ONLY, name


def test_generic_handle_carries_kind_name_folder_and_type() -> None:
    handle = resource.asset(
        name="InvoiceThreshold", folder_path="Finance/Shared", type="integer"
    )
    assert handle == ResourceHandle(
        kind="asset",
        name="InvoiceThreshold",
        folder_path="Finance/Shared",
        type="integer",
    )
    assert handle.binding_key == "InvoiceThreshold.Finance/Shared"


@pytest.mark.parametrize("folder", [None, "", "  ", ".", "solution_folder"])
def test_the_projects_own_folder_is_none(folder: str | None) -> None:
    handle = resource.queue(name="Review", folder_path=folder)
    assert handle.folder_path is None
    assert handle.binding_key == "Review"
    assert normalize_folder_path(folder) is None


def test_handles_are_frozen() -> None:
    handle = resource.queue(name="Review")
    with pytest.raises(ValidationError):
        handle.name = "Other"  # type: ignore[misc]


def test_a_blank_name_is_rejected() -> None:
    with pytest.raises(ValidationError, match="non-blank name"):
        resource.bucket(name="  ")


def test_a_type_on_a_kind_without_one_is_rejected() -> None:
    with pytest.raises(ValidationError, match="takes no type"):
        ResourceHandle(kind="queue", name="Review", type="text")


@pytest.mark.parametrize(
    ("method", "kind"),
    [
        ("mcp_server", "mcpServer"),
        ("remote_a2a_agent", "remoteA2aAgent"),
        ("memory_space", "memorySpace"),
        ("business_rule", "businessRule"),
        ("index", "index"),
        ("app", "app"),
        ("ontology", "ontology"),
        ("process", "process"),
    ],
)
def test_snake_case_methods_declare_camel_case_kinds(method: str, kind: str) -> None:
    handle = getattr(resource, method)(name="X", folder_path="Shared")
    assert (handle.kind, handle.name, handle.folder_path) == (kind, "X", "Shared")


def test_entity_has_no_folder() -> None:
    handle = resource.entity(name="Invoices")
    assert isinstance(handle, EntityHandle)
    assert (handle.kind, handle.folder_path, handle.binding_key) == (
        "entity",
        None,
        "Invoices",
    )
    with pytest.raises(TypeError):
        resource.entity(name="Invoices", folder_path="Finance")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        EntityHandle(name="Invoices", folder_path="Finance")  # type: ignore[arg-type]


def test_connection_is_identified_by_its_id() -> None:
    handle = resource.connection(
        id="3121165f-ce9b-4503-8c10-289ae6b21bd8",
        connector="uipath-slack",
        name="Finance Slack",
    )
    assert handle == ConnectionHandle(
        id="3121165f-ce9b-4503-8c10-289ae6b21bd8",
        connector="uipath-slack",
        name="Finance Slack",
    )
    assert handle.kind == "connection"
    assert handle.binding_key == "3121165f-ce9b-4503-8c10-289ae6b21bd8"
    with pytest.raises(ValidationError, match="connector"):
        resource.connection(id="3121165f-ce9b-4503-8c10-289ae6b21bd8", connector=" ")


@pytest.mark.parametrize("version", [None, "", "  ", "latest", "LATEST", " latest "])
def test_skill_bundle_without_a_version_takes_the_latest(version: str | None) -> None:
    handle = resource.skill_bundle(
        name="finance", folder_path="Shared/Skills", version=version
    )
    assert isinstance(handle, SkillBundleHandle)
    assert (handle.version_mode, handle.version) == (VersionMode.LATEST, None)


@pytest.mark.parametrize("version", ["7", "v1.2", "sha256:abc"])
def test_skill_bundle_with_a_version_is_pinned(version: str) -> None:
    handle = resource.skill_bundle(name="finance", version=version)
    assert (handle.version_mode, handle.version) == (VersionMode.PINNED, version)


def test_a_pinned_skill_bundle_needs_a_version() -> None:
    with pytest.raises(ValidationError, match="needs a version"):
        SkillBundleHandle(name="finance", version_mode=VersionMode.PINNED)
