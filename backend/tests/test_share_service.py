"""分享服务契约：token 只存 hash、公开视图裁剪、过期/撤销失败、访问计数。"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.errors import AppError, ErrorCode
from app.db.base import Base
from app.models.booking import Booking
from app.models.expense import Expense
from app.models.moment import Moment
from app.models.packing import PackingItem, PackingList
from app.models.plan import PlanItem
from app.models.share import ShareLink
from app.models.transport import Transport
from app.models.trip import Trip
from app.services import share_service as ss
from app.services.map.coord import wgs84_to_gcj02


@pytest.fixture()
def db():
    import app.models  # 触发动态导入，填充 Base.metadata

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture()
def trip(db):
    row = Trip(
        id="t1", owner_id="u1", title="苏州三日游", destination="苏州",
        start_date=date(2026, 11, 25), end_date=date(2026, 11, 27),
        status="planned", cover_url="https://example.test/cover.jpg",
    )
    db.add(row)
    db.commit()
    return row


def test_token_only_hash_stored(db, trip):
    result = ss.create_share(db, "t1", title="公开版", include_expenses=False)
    assert result["token"]
    assert result["url"] == f"/share/{result['token']}"
    row = db.get(ShareLink, result["id"])
    assert row.token_hash != result["token"]
    assert row.token_hash == hashlib.sha256(result["token"].encode()).hexdigest()
    assert "token" not in row.__dict__  # 明文绝不落库


def test_public_view_trims_expenses(db, trip):
    db.add(Expense(trip_id="t1", amount=Decimal("88.50"), category="food"))
    db.add(Transport(trip_id="t1", mode="train", from_name="上海", to_name="苏州",
                     price=Decimal("39.5")))
    db.add(Booking(trip_id="t1", type="hotel", vendor="某酒店", amount=Decimal("300")))
    db.commit()

    result = ss.create_share(db, "t1", include_expenses=False)
    view = ss.public_view(db, result["token"])
    assert view["expenses"] is None
    dumped = json.dumps(view, ensure_ascii=False)
    assert "amount" not in dumped and "88.5" not in dumped
    assert view["trip"]["title"] == "苏州三日游"
    assert view["transports"] and view["bookings"]


def test_public_view_includes_expenses_when_enabled(db, trip):
    db.add(Expense(trip_id="t1", amount=Decimal("88.50"), category="food"))
    db.commit()
    result = ss.create_share(db, "t1", include_expenses=True)
    view = ss.public_view(db, result["token"])
    assert isinstance(view["expenses"], list) and len(view["expenses"]) == 1
    assert view["expenses"][0]["amount"] == 88.5


def test_moments_only_public(db, trip):
    db.add(Moment(trip_id="t1", content="公开的瞬间", is_public=True))
    db.add(Moment(trip_id="t1", content="私密的瞬间", is_public=False))
    db.commit()
    result = ss.create_share(db, "t1", include_moments=True)
    view = ss.public_view(db, result["token"])
    assert len(view["moments"]) == 1
    assert view["moments"][0]["content"] == "公开的瞬间"


def test_packing_shape(db, trip):
    db.add(PackingList(id="pl1", trip_id="t1", name="默认清单", sort_key="a"))
    db.add(PackingItem(list_id="pl1", name="雨伞", qty=1, checked=False, sort_key="a"))
    db.commit()
    result = ss.create_share(db, "t1", include_packing=True)
    view = ss.public_view(db, result["token"])
    assert view["packing"][0]["list"]["name"] == "默认清单"
    assert view["packing"][0]["items"][0]["name"] == "雨伞"


def test_expired_and_revoked_fail(db, trip):
    expired = ss.create_share(db, "t1", expires_days=-1)
    with pytest.raises(AppError) as exc:
        ss.validate(db, expired["token"])
    assert exc.value.code == ErrorCode.NOT_FOUND

    revoked = ss.create_share(db, "t1")
    ss.revoke_share(db, "t1", revoked["id"])
    with pytest.raises(AppError) as exc:
        ss.validate(db, revoked["token"])
    assert exc.value.code == ErrorCode.NOT_FOUND


def test_view_count_and_list_shapes(db, trip):
    result = ss.create_share(db, "t1")
    ss.public_view(db, result["token"])
    ss.public_view(db, result["token"])
    assert db.get(ShareLink, result["id"]).view_count == 2
    items = ss.list_shares(db, "t1")
    assert items
    assert all("token" not in item and "token_hash" not in item for item in items)


def test_public_view_route_coords_and_map_config(db, trip):
    """公开视图必须带行程日与全部计划项（含无坐标项），坐标保留 coord_system 原样标记，
    并给出匿名可加载的底图配置，前端据此归一化 + 按底图坐标系转换后绘制连线与标记。"""
    from app.models.trip import TripDay

    db.add(TripDay(id="d1", trip_id="t1", day_index=1, sort_key="d000001",
                   date=date(2026, 11, 25), title="苏州古城"))
    g_lng, g_lat = wgs84_to_gcj02(116.407, 39.904)
    db.add(PlanItem(id="i1", trip_id="t1", title="故宫", type="place",
                    day_id="d1", sort_key="a", lng=116.397, lat=39.918,
                    coord_system="WGS84"))
    db.add(PlanItem(id="i2", trip_id="t1", title="天安门", type="place",
                    day_id="d1", sort_key="b", lng=g_lng, lat=g_lat,
                    coord_system="GCJ02"))
    # 待规划池（day_id 为空）排在末尾
    db.add(PlanItem(id="i3", trip_id="t1", title="鸟巢", type="place",
                    day_id=None, sort_key="a", lng=116.397, lat=39.993,
                    coord_system="WGS84"))
    # 无坐标的项也要出现在每日行程里（地图会忽略它，列表不能丢）
    db.add(PlanItem(id="i4", trip_id="t1", title="备注", type="note",
                    day_id="d1", sort_key="c", lng=None, lat=None))
    db.commit()

    view = ss.public_view(db, ss.create_share(db, "t1")["token"])

    assert view["trip_days"] == [
        {"id": "d1", "day_index": 1, "date": "2026-11-25", "title": "苏州古城"}
    ]
    items = view["plan_items"]
    # 天内按 sort_key，待规划池排末尾；无坐标条目同样下发
    assert [i["id"] for i in items] == ["i1", "i2", "i4", "i3"]
    assert items[0]["coord_system"] == "WGS84"
    assert items[1]["coord_system"] == "GCJ02"
    assert items[2]["lng"] is None
    # 坐标按入库原值返回（不在后端做底图转换），coord_system 如实标记供前端归一化
    assert items[1]["lng"] == pytest.approx(g_lng)
    assert items[1]["lat"] == pytest.approx(g_lat)

    # 公开底图配置：直连上游瓦片（免 key、无密钥占位）、含 coordSystem，匿名可加载
    m = view["map"]
    assert m and m["coordSystem"] == "GCJ02"
    tiles = m["style"]["sources"]["raster-amap"]["tiles"]
    assert tiles and all("autonavi.com" in t for t in tiles)
    assert all("{key}" not in t and "/api/v1/map/tiles" not in t for t in tiles)


def test_public_view_no_coords_still_has_map_config(db, trip):
    """没有带坐标的计划项时 plan_items 为空，但底图配置仍下发（前端可决定不渲染地图）。"""
    view = ss.public_view(db, ss.create_share(db, "t1")["token"])
    assert view["plan_items"] == []
    assert view["map"] and view["map"]["coordSystem"]
