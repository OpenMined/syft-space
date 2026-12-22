"""Saved presets: per tenant, named once, stored unread; and the target's preset."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect

from syft_space.components.benchmarks.presets import PresetHandler
from syft_space.components.benchmarks.repository import BenchmarkPresetRepository
from syft_space.components.benchmarks.schemas import PresetRequest
from syft_space.components.shared.database import AsyncDatabase

ALEMBIC_INI = Path(__file__).resolve().parents[3] / "syft_space" / "alembic.ini"

TENANT = SimpleNamespace(id=uuid4(), name="default")
OTHER = SimpleNamespace(id=uuid4(), name="other")


def _presets(db: AsyncDatabase) -> PresetHandler:
    return PresetHandler(BenchmarkPresetRepository(db))


async def test_a_preset_keeps_its_values_as_given(main_db: AsyncDatabase) -> None:
    handler = _presets(main_db)
    values = {"windowDays": 1, "models": ["openai/gpt-5.5"], "challenge": True}
    saved = await handler.create(
        TENANT, PresetRequest(name="  la diaria weekly ", values=values)
    )
    assert saved.name == "la diaria weekly"
    [listed] = await handler.list(TENANT)
    assert listed.id == saved.id
    assert listed.values == values


async def test_presets_are_the_tenants_own(main_db: AsyncDatabase) -> None:
    handler = _presets(main_db)
    mine = await handler.create(TENANT, PresetRequest(name="Daily"))
    assert await handler.list(OTHER) == []
    with pytest.raises(HTTPException) as refused:
        await handler.delete(OTHER, mine.id)
    assert refused.value.status_code == 404


async def test_a_name_is_used_once_case_ignored(main_db: AsyncDatabase) -> None:
    handler = _presets(main_db)
    await handler.create(TENANT, PresetRequest(name="Daily"))
    with pytest.raises(HTTPException) as refused:
        await handler.create(TENANT, PresetRequest(name="daily"))
    assert refused.value.status_code == 409
    # Another tenant may use it.
    await handler.create(OTHER, PresetRequest(name="Daily"))


async def test_updating_keeps_the_name_and_replaces_the_values(
    main_db: AsyncDatabase,
) -> None:
    handler = _presets(main_db)
    saved = await handler.create(
        TENANT, PresetRequest(name="Daily", values={"repeat": False})
    )
    updated = await handler.update(
        TENANT, saved.id, PresetRequest(name="Daily", values={"repeat": True})
    )
    assert updated.values == {"repeat": True}


async def test_renaming_onto_another_preset_is_refused(main_db: AsyncDatabase) -> None:
    handler = _presets(main_db)
    await handler.create(TENANT, PresetRequest(name="Daily"))
    weekly = await handler.create(TENANT, PresetRequest(name="Weekly"))
    with pytest.raises(HTTPException) as refused:
        await handler.update(TENANT, weekly.id, PresetRequest(name="DAILY"))
    assert refused.value.status_code == 409


async def test_a_deleted_preset_is_gone(main_db: AsyncDatabase) -> None:
    handler = _presets(main_db)
    saved = await handler.create(TENANT, PresetRequest(name="Daily"))
    await handler.delete(TENANT, saved.id)
    assert await handler.list(TENANT) == []


def test_a_blank_name_is_refused() -> None:
    with pytest.raises(ValueError):
        PresetRequest(name="   ")


def test_the_migration_adds_the_table_and_the_targets_preset(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
    cfg = Config(str(ALEMBIC_INI))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "d2b7e5a9c314")
    columns = {c["name"] for c in inspect(engine).get_columns("benchmark_targets")}
    tables = set(inspect(engine).get_table_names())
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "b930ead91a9e")
    after = inspect(engine)
    left = {c["name"] for c in after.get_columns("benchmark_targets")}
    gone = "benchmark_presets" not in set(after.get_table_names())
    engine.dispose()
    assert "preset" in columns and "benchmark_presets" in tables
    assert "preset" not in left and gone
