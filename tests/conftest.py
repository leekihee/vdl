"""모든 테스트가 사용자 데이터 폴더를 건드리지 않게 한다."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("VDL_HOME", str(tmp_path_factory.mktemp("vdl-home")))
