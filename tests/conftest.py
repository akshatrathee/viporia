"""Test configuration and fixtures for VIPORIA services."""

from __future__ import annotations

import os
import tempfile

import pytest


@pytest.fixture
def temp_db(tmp_path):
    """Return path to a temporary SQLite database."""
    db_path = str(tmp_path / "test_pipeline.db")
    os.environ["PIPELINE_DB_PATH"] = db_path
    return db_path


@pytest.fixture
def temp_vault(tmp_path):
    """Return path to a temporary vault directory with standard structure."""
    vault = tmp_path / "vault"
    for folder in ["Raw", "Inbox", "Processed", "Linked", "_Inbox", "_meta"]:
        (vault / folder).mkdir(parents=True)
    os.environ["VAULT_PATH"] = str(vault)
    return vault
