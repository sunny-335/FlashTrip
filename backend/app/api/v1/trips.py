"""行程 API：CRUD、当前行程、概览、行程日 CRUD。"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from sqlalchemy import case, func, text
from sqlalchemy.orm import Session

from app.api.v1.deps import get_db, require_permission, require_user
from app.core.errors import AppError, ErrorCode
from app.core.response import ok
from app.core.security import new_id
from app.models.config import UserPreferences
from app.models.plan import PlanItem
from app.models.trip import Trip, TripDay
from app.schemas.common import dump, dump_many
from app.schemas.trip import (
    TripCreate,
    TripDayCreate,
    TripDayOut,
    TripDayUpdate,
    TripOut,
    TripUpdate,
    normalize_people,
)
from app.services import trip_duration_service

router = APIRouter(tags=["trips"])


def _trip_or_404(db: Session, trip_id: str) -> Trip:
    trip = db.get(Trip, trip_id)
    if trip is None:
        raise AppError(ErrorCode.NOT_FOUND, "行程不存在")
    return trip


def _trip_out(trip: Trip) -> dict:
    """TripOut 序列化 + 派生行程天数（非 ORM 字段）。"""
    data = dump(TripOut, trip)
    data["duration_days"] = trip_duration_service.duration_days(trip.start_date, trip.end_date)
    return data


def _day_or_404(db: Session, trip_id: str, day_id: str) -> TripDay:
    day = db.get(TripDay, day_id)
    if day is None or day.trip_id != trip_id:
        raise AppError(ErrorCode.NOT_FOUND, "行程日不存在")
    return day


@router.get("/trips")
def list_trips(
    request: Request,
    status: str = "all",
    db: Session = Depends(get_db),
    user=Depends(require_user),
):
    if status not in ("all", "completed", "active"):
        raise AppError(ErrorCode.VALIDATION, "status 只支持 all / completed / active")
    query = db.query(Trip).filter(Trip.owner_id == user.id)
    if status == "completed":
        query = query.filter(Trip.status == "completed")
    elif status == "active":
        query = query.filter(Trip.status.in_(("planned", "ongoing")))
    rows = query.order_by(Trip.start_date, Trip.created_at).all()
    return ok([_trip_out(row) for row in rows], request_id=getattr(request.state, "request_id", ""))


@router.post("/trips")
def create_trip(
    payload: TripCreate,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("trip:settings")),
):
    # 出行人群校验：人数 >= 1、儿童数约束、未带儿童时强制归零
    data = payload.model_dump()
    tc, cc = normalize_people(data["traveler_count"], data["has_children"], data["children_count"])
    data["traveler_count"], data["children_count"] = tc, cc
    trip = Trip(id=new_id(), owner_id=user.id, **data)
    db.add(trip)
    db.commit()
    return ok(_trip_out(trip), request_id=getattr(request.state, "request_id", ""))


@router.get("/trips/{trip_id}")
def get_trip(
    trip_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("trip:read")),
):
    return ok(
        _trip_out(_trip_or_404(db, trip_id)),
        request_id=getattr(request.state, "request_id", ""),
    )


@router.put("/trips/{trip_id}")
def update_trip(
    trip_id: str,
    payload: TripUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("trip:settings")),
):
    trip = _trip_or_404(db, trip_id)
    changes = payload.model_dump(exclude_unset=True)
    # 天数联动参数不落库：duration_days 参与日期推算，confirm_shrink 仅控制缩短是否执行
    duration_input = changes.pop("duration_days", None)
    changes.pop("confirm_shrink", None)
    # 目的地文本变化而未被可靠 POI 坐标替换时，旧坐标立即失效。
    # 兼容仍只提交 destination 的旧客户端，避免文本与坐标错配。
    if "destination" in changes and changes["destination"] != trip.destination:
        changes.setdefault("destination_lng", None)
        changes.setdefault("destination_lat", None)
    date_keys = ("start_date", "end_date")

    # 用「合并后的最终值」校验，保证局部更新也满足人数/儿童数约束
    tc, cc = normalize_people(
        changes.get("traveler_count", trip.traveler_count),
        changes.get("has_children", trip.has_children),
        changes.get("children_count", trip.children_count),
    )
    changes["traveler_count"] = tc
    changes["children_count"] = cc
    # 先应用非日期字段（日期由联动服务统一处理）
    for key, value in changes.items():
        if key in date_keys:
            continue
        setattr(trip, key, value)

    merged_dates = {key: value for key, value in changes.items() if key in date_keys}
    if duration_input is not None:
        merged_dates["duration_days"] = duration_input
    need_duration = bool(merged_dates) or bool(payload.confirm_shrink)
    if need_duration:
        start, end, target_days = trip_duration_service.compute_date_range(trip, merged_dates)
        result = trip_duration_service.apply_duration(
            db,
            trip,
            start,
            end,
            target_days,
            confirm_shrink=bool(payload.confirm_shrink),
            user_id=getattr(user, "id", None),
        )
        if result.get("preview"):
            # 预览不落库：回滚此前内存改动，待用户带 confirm_shrink=true 重放
            db.rollback()
            return ok(
                {**_trip_out(_trip_or_404(db, trip_id)), "duration_change": result},
                request_id=getattr(request.state, "request_id", ""),
            )
        return ok(
            {**_trip_out(trip), "duration_change": result},
            request_id=getattr(request.state, "request_id", ""),
        )
    db.commit()
    return ok(_trip_out(trip), request_id=getattr(request.state, "request_id", ""))


@router.delete("/trips/{trip_id}")
def delete_trip(
    trip_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("trip:settings")),
):
    trip = _trip_or_404(db, trip_id)
    trip.deleted_at = datetime.now(timezone.utc)  # 软删
    db.commit()
    return ok({"deleted": trip_id}, request_id=getattr(request.state, "request_id", ""))


@router.put("/trips/{trip_id}/current")
def set_current_trip(
    trip_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("trip:settings")),
):
    """设置当前行程：写入 UserPreferences.current_trip_id（不修改行程本身）。"""
    _trip_or_404(db, trip_id)
    prefs = db.get(UserPreferences, user.id)
    if prefs is None:
        db.add(
            UserPreferences(
                user_id=user.id,
                current_trip_id=trip_id,
                theme="light",
                default_map_provider_id="amap",
                ai_tools_enabled=False,
            )
        )
    else:
        prefs.current_trip_id = trip_id
    db.commit()
    return ok({"current_trip_id": trip_id}, request_id=getattr(request.state, "request_id", ""))


@router.get("/trips/{trip_id}/overview")
def trip_overview(
    trip_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("trip:read")),
):
    trip = _trip_or_404(db, trip_id)
    days_count = (
        db.execute(
            text("SELECT COUNT(*) FROM trip_days WHERE trip_id = :t AND deleted_at IS NULL"),
            {"t": trip_id},
        ).scalar()
        or 0
    )
    item_count, planned, geo = (
        db.query(
            func.count(PlanItem.id),
            func.coalesce(func.sum(case((PlanItem.day_id.is_not(None), 1), else_=0)), 0),
            func.coalesce(
                func.sum(
                    case(
                        (PlanItem.lng.is_not(None) & PlanItem.lat.is_not(None), 1),
                        else_=0,
                    )
                ),
                0,
            ),
        )
        .filter(PlanItem.trip_id == trip_id)
        .one()
    )
    item_count = int(item_count)
    planned = int(planned)
    return ok(
        {
            "trip": _trip_out(trip),
            "days_count": int(days_count),
            "item_count": item_count,
            "planned_count": planned,
            "unplanned_count": item_count - planned,
            "geocoded_count": int(geo),
        },
        request_id=getattr(request.state, "request_id", ""),
    )


@router.get("/trips/{trip_id}/plan/options")
def plan_options(
    trip_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("trip:read")),
):
    """供预订 / 交通 / 费用下拉选择：行程日 + 计划项（只读）。"""
    _trip_or_404(db, trip_id)
    days = (
        db.query(TripDay)
        .filter(TripDay.trip_id == trip_id)
        .order_by(TripDay.sort_key, TripDay.day_index)
        .all()
    )
    items = db.query(PlanItem).filter(PlanItem.trip_id == trip_id).all()
    return ok(
        {
            "days": [
                {
                    "id": d.id,
                    "day_index": d.day_index,
                    "date": d.date.isoformat() if d.date else None,
                    "title": d.title,
                }
                for d in days
            ],
            "items": [
                {"id": i.id, "title": i.title, "type": i.type, "day_id": i.day_id}
                for i in items
            ],
        },
        request_id=getattr(request.state, "request_id", ""),
    )


# ---------------------------------------------------------------- 行程日

@router.get("/trips/{trip_id}/days")
def list_days(
    trip_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("trip:read")),
):
    _trip_or_404(db, trip_id)
    rows = (
        db.query(TripDay)
        .filter(TripDay.trip_id == trip_id)
        .order_by(TripDay.sort_key, TripDay.day_index)
        .all()
    )
    return ok(dump_many(TripDayOut, rows), request_id=getattr(request.state, "request_id", ""))


@router.post("/trips/{trip_id}/days")
def create_day(
    trip_id: str,
    payload: TripDayCreate,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("plan:write")),
):
    _trip_or_404(db, trip_id)
    day_index = payload.day_index
    if day_index is None:
        mx = db.execute(
            text("SELECT MAX(day_index) FROM trip_days WHERE trip_id = :t AND deleted_at IS NULL"),
            {"t": trip_id},
        ).scalar()
        day_index = int(mx or 0) + 1
    exists = (
        db.query(TripDay)
        .filter(TripDay.trip_id == trip_id, TripDay.day_index == day_index)
        .first()
    )
    if exists is not None:
        raise AppError(ErrorCode.CONFLICT, "该天序号已存在")
    data = payload.model_dump(exclude={"day_index", "sort_key"})
    day = TripDay(
        id=new_id(),
        trip_id=trip_id,
        day_index=day_index,
        sort_key=payload.sort_key or f"d{day_index:06d}",
        **data,
    )
    db.add(day)
    db.commit()
    return ok(dump(TripDayOut, day), request_id=getattr(request.state, "request_id", ""))


@router.put("/trips/{trip_id}/days/{day_id}")
def update_day(
    trip_id: str,
    day_id: str,
    payload: TripDayUpdate,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("plan:write")),
):
    day = _day_or_404(db, trip_id, day_id)
    changes = payload.model_dump(exclude_unset=True)
    new_index = changes.get("day_index")
    if new_index is not None and new_index != day.day_index:
        clash = (
            db.query(TripDay)
            .filter(
                TripDay.trip_id == trip_id,
                TripDay.day_index == new_index,
                TripDay.id != day_id,
            )
            .first()
        )
        if clash is not None:
            raise AppError(ErrorCode.CONFLICT, "该天序号已存在")
    for key, value in changes.items():
        if key == "sort_key" and not value:
            continue
        setattr(day, key, value)
    db.commit()
    return ok(dump(TripDayOut, day), request_id=getattr(request.state, "request_id", ""))


@router.delete("/trips/{trip_id}/days/{day_id}")
def delete_day(
    trip_id: str,
    day_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user=Depends(require_permission("plan:write")),
):
    day = _day_or_404(db, trip_id, day_id)
    # 该天的条目回到待规划池，避免悬挂 day_id
    for item in (
        db.query(PlanItem)
        .filter(PlanItem.trip_id == trip_id, PlanItem.day_id == day_id)
        .all()
    ):
        item.day_id = None
    day.deleted_at = datetime.now(timezone.utc)
    db.commit()
    return ok({"deleted": day_id}, request_id=getattr(request.state, "request_id", ""))
