"""Plugin schemas: declared runtime resources serialize without null desktops."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from apps.plugins.schemas import PluginResources, PluginResourcesOut


def test_absent_resources_serialize_as_an_empty_object():
    assert PluginResources().model_dump() == {}
    assert PluginResources.model_validate({}).model_dump(exclude_none=True) == {}


@pytest.mark.parametrize("activation", ["server_start", "first_tool"])
def test_a_declared_desktop_keeps_its_activation(activation):
    resources = PluginResources.model_validate({"desktop": {"activation": activation}})
    assert resources.model_dump() == {"desktop": {"activation": activation}}
    assert PluginResourcesOut.model_validate(resources.model_dump()).model_dump() == {
        "desktop": {"activation": activation}
    }


def test_a_desktop_without_activation_starts_with_the_server():
    resources = PluginResources.model_validate({"desktop": {}})
    assert resources.model_dump() == {"desktop": {"activation": "server_start"}}


@pytest.mark.parametrize(
    "raw",
    [{"gpu": True}, {"desktop": {"activation": "later"}}, {"desktop": {"size": 1}}],
)
def test_unknown_resources_are_refused(raw):
    with pytest.raises(ValidationError):
        PluginResources.model_validate(raw)
