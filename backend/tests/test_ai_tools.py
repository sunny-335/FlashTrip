"""AI tools 单元测试：add_plan_item 缺少坐标时自动地理编码补全 WGS84。

全程 monkeypatch search_poi，绝不发起真实地理编码请求。
"""
from __future__ import annotations

from types import SimpleNamespace

from app.services.ai import tools as tools_module
from app.services.ai.tools import _ensure_plan_item_coordinates, _has_coords


class _FakeDB:
    def __init__(self, trip=None):
        self._trip = trip

    def get(self, model, trip_id):  # noqa: ARG002  仅按 trip_id 返回预置行程
        return self._trip


def test_has_coords_detects_present_coordinates():
    assert _has_coords({"lng": 116.4, "lat": 39.9}) is True
    # (0,0) 视为无效（Null 岛），仍应尝试补全
    assert _has_coords({"lng": 0, "lat": 0}) is False
    assert _has_coords({"lng": 116.4}) is False
    assert _has_coords({"lat": 39.9}) is False
    assert _has_coords({}) is False


def test_ensure_coords_preserves_provided_coords_and_skips_geocode(monkeypatch):
    called = {"n": 0}

    def fake_search(*_args, **_kwargs):
        called["n"] += 1
        return []

    monkeypatch.setattr(tools_module, "search_poi", fake_search)
    args = {"name": "故宫", "lng": 116.4, "lat": 39.9, "coord_system": "GCJ02"}
    _ensure_plan_item_coordinates(args, "t1", _FakeDB(), {})
    assert called["n"] == 0  # 已有坐标不调用地理编码
    assert args["lng"] == 116.4 and args["lat"] == 39.9
    assert args["coord_system"] == "GCJ02"  # 不覆盖模型给的坐标系


def test_ensure_coords_defaults_to_wgs84_when_coords_present(monkeypatch):
    monkeypatch.setattr(tools_module, "search_poi", lambda *_a, **_k: [])
    args = {"name": "故宫", "lng": 116.4, "lat": 39.9}
    _ensure_plan_item_coordinates(args, "t1", _FakeDB(), {})
    assert args["coord_system"] == "WGS84"


def test_ensure_coords_fills_wgs84_when_missing(monkeypatch):
    poi = {
        "lng": 116.397, "lat": 39.908, "coord_system": "WGS84",
        "name": "故宫博物院", "address": "北京市东城区景山前街4号",
    }
    seen = {}

    def fake_search(db, cfg, *, query, city=None, limit=20, categories=None):  # noqa: ARG001
        seen["query"] = query
        seen["city"] = city
        return [poi]

    monkeypatch.setattr(tools_module, "search_poi", fake_search)
    trip = SimpleNamespace(destination="北京")
    args = {"name": "故宫", "day_index": 1}
    _ensure_plan_item_coordinates(args, "t1", _FakeDB(trip), {})
    assert args["lng"] == 116.397
    assert args["lat"] == 39.908
    assert args["coord_system"] == "WGS84"
    assert args["address"] == "北京市东城区景山前街4号"
    assert seen["query"] == "故宫"
    assert seen["city"] == "北京"  # 行程目的地作为城市提示


def test_ensure_coords_degrades_when_no_results(monkeypatch):
    monkeypatch.setattr(tools_module, "search_poi", lambda *_a, **_k: [])
    args = {"name": "某个不知名地点"}
    _ensure_plan_item_coordinates(args, "t1", _FakeDB(), {})
    assert "lng" not in args and "lat" not in args  # 无结果不强行写坐标


def test_ensure_coords_degrades_when_geocode_raises(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("geo service down")

    monkeypatch.setattr(tools_module, "search_poi", boom)
    args = {"name": "故宫"}
    _ensure_plan_item_coordinates(args, "t1", _FakeDB(), {})  # 不抛异常，不阻断写入
    assert "lng" not in args
