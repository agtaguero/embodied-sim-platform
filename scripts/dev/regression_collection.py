"""Record the offline pytest session's actual selection before running any test."""

import json
from pathlib import Path

import pytest


_DESELECTED = pytest.StashKey[list[str]]()


def pytest_addoption(parser):
    parser.addoption("--regression-collection", type=Path, required=True)


def pytest_deselected(items):
    for item in items:
        item.config.stash.setdefault(_DESELECTED, []).append(item.nodeid)


def pytest_collection_finish(session):
    config = session.config
    # The offline runner launches a single pytest process. Never merge worker inventories.
    with config.getoption("--regression-collection").open("x", encoding="utf-8") as output:
        json.dump(dict(selection=config.getoption("markexpr"), selected=[item.nodeid for item in session.items],
                       deselected=config.stash.get(_DESELECTED, [])), output)
