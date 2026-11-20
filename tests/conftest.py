import pytest

from packages.analysis.pose.extractor import PoseExtractor


@pytest.fixture
def synthetic_pose_rig(monkeypatch):
    """合成影片測試明確開啟色標解碼，正式抽取器預設只使用模型。"""
    initialize = PoseExtractor.__init__

    def initialize_fixture(self, model_path=None, *, allow_synthetic_rig=True):
        initialize(self, model_path, allow_synthetic_rig=allow_synthetic_rig)

    monkeypatch.setattr(PoseExtractor, "__init__", initialize_fixture)
