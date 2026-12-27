"""Share the tests out over several machines: `PYTHONPATH=.github pytest -p ci_parts --part 2/4`.

Every test is in exactly one part. The parts are taken in turn from the sorted names, so that the slow browser
tests, which stand together in one file, are spread over all of them. Tests marked `together` stay in one part.
"""

import re

import pytest


def pytest_addoption(parser):
    parser.addoption("--part", help="which share of the tests to run, such as 2/3")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    wanted = config.getoption("--part")
    if wanted is None:
        return
    found = re.fullmatch(r"([1-9]\d*)/([1-9]\d*)", wanted)
    if not found or int(found[1]) > int(found[2]):
        raise pytest.UsageError(f"--part {wanted}: write it as 2/3")
    part, parts = int(found[1]), int(found[2])
    names = [_name(item) for item in items]
    wanted = set(sorted(set(names))[part - 1 :: parts])
    mine = {i for i, name in enumerate(names) if name in wanted}
    config.hook.pytest_deselected(items=[item for i, item in enumerate(items) if i not in mine])
    items[:] = [item for i, item in enumerate(items) if i in mine]


def _name(item):
    mark = item.get_closest_marker("together")
    return f"{item.nodeid.partition('::')[0]}::{mark.args[0]}" if mark else item.nodeid
