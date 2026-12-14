"""Tests for the task->model routing table.

The mapping is pure: no network, no filesystem. It is the piece of
``mi_orquestador`` that can be verified without an API key, so it carries the
weight of the unit suite.

Since 2026-08-30 the project runs on free-tier models only, which makes two
properties load-bearing: every id must be a ``:free`` variant, and every route
must carry a fallback chain because free ids are withdrawn without notice.
"""

import pytest

from src.mi_orquestador.routes import ROUTES, Route, TaskKind, route_for


def test_every_task_kind_has_a_route():
    # Arrange / Act
    missing = [kind for kind in TaskKind if kind not in ROUTES]

    # Assert
    assert missing == []


def test_every_model_is_a_free_variant():
    # Arrange / Act / Assert -- a paid id slipping in is the failure that costs
    # money silently, so it is asserted over the whole table.
    for kind in TaskKind:
        for model in route_for(kind).models:
            assert model.endswith(":free"), f"{kind.name} routes to paid {model}"


def test_every_route_has_at_least_one_fallback():
    # Arrange / Act / Assert -- free ids get withdrawn; a single-entry chain
    # means the task dies the day its model disappears.
    for kind in TaskKind:
        assert len(route_for(kind).models) >= 2


def test_model_returns_the_head_of_the_chain():
    # Arrange
    route = Route(models=("a/b:free", "c/d:free"), timeout_s=60.0, max_output_tokens=10)

    # Act / Assert
    assert route.model == "a/b:free"


def test_fallbacks_excludes_the_primary():
    # Arrange
    route = Route(models=("a/b:free", "c/d:free"), timeout_s=60.0, max_output_tokens=10)

    # Act / Assert
    assert route.fallbacks == ("c/d:free",)


def test_route_for_rejects_a_non_task_kind():
    # Arrange
    not_a_kind = "planificacion"

    # Act / Assert
    with pytest.raises(TypeError):
        route_for(not_a_kind)


def test_review_does_not_share_a_vendor_with_planning():
    # Arrange -- a reviewer from the writer's own lineage is a weaker reviewer.
    planning_vendor = route_for(TaskKind.PLANIFICACION).model.split("/")[0]
    review_vendor = route_for(TaskKind.REVISION).model.split("/")[0]

    # Assert
    assert planning_vendor != review_vendor


def test_summary_route_is_the_shortest():
    # Arrange
    resumen = route_for(TaskKind.RESUMEN)
    planificacion = route_for(TaskKind.PLANIFICACION)

    # Assert
    assert resumen.max_output_tokens < planificacion.max_output_tokens
    assert resumen.timeout_s < planificacion.timeout_s


def test_every_timeout_exceeds_the_ollama_bridge_ceiling():
    # Arrange -- ollama_bridge._OLLAMA_TIMEOUT_S is 10.0, and that ceiling is
    # precisely what made long reasoning impossible. Free endpoints are queued
    # behind paid traffic, so they need more headroom, not less.
    legacy_ceiling_s = 10.0

    # Act / Assert
    for kind in TaskKind:
        assert route_for(kind).timeout_s > legacy_ceiling_s


def test_routes_are_immutable():
    # Arrange
    route = route_for(TaskKind.CODIGO)

    # Act / Assert
    with pytest.raises(Exception):
        route.models = ()  # type: ignore[misc]
    with pytest.raises(Exception):
        ROUTES[TaskKind.CODIGO] = route  # type: ignore[index]


def test_model_ids_are_namespaced():
    # Arrange / Act / Assert -- OpenRouter ids are always "vendor/model".
    for kind in TaskKind:
        for model in route_for(kind).models:
            assert "/" in model
