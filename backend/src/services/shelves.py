"""上架顺序单的架位预留。

业务规则：
- 每件馆藏占一格，整张顺序单必须落在同一段连续空架位上。
- 空位总数够但凑不出连续一段时，整单进入 waiting 等候，不占任何架位。
- 未签署的预留到期即失效并让出架位。回收任务（reaper）只是加速器：
  每次预留、签署、回收和查看都会按到期时间惰性清理，所以回收任务停摆时
  别的单仍能领到空出来的架位。
- 签署与回收在同一事务、同一行锁上互斥，只有一方能生效；签署后的架位
  随顺序单永久固定，不再到期，也不能回收。
- 相同 request_key 或同一顺序单的重复请求返回已有预留，绝不重复占位；
  活动键上的唯一索引保证并发重试也不会多占一格。
- 一格在同一时刻只能由一张顺序单占用，由 shelf_holds.slot_id 唯一约束兜底。
"""

from __future__ import annotations

import os
import uuid
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError

from src.config.settings import engine
from src.constants.workflow import ReservationStatus
from src.models.tables import (audit, evidence, shelf_holds, shelf_reservations,
                               shelf_slots)
from src.utils.time import utc_now

DEFAULT_TTL_SECONDS = 900
SLOT_COUNT = max(1, int(os.getenv('SHELF_SLOT_COUNT', '24')))
MAX_TTL_SECONDS = 7 * 24 * 3600


def _stamp(moment=None):
    return (moment or utc_now()).isoformat(timespec='microseconds')


def _after(now, seconds):
    return _stamp(now + timedelta(seconds=seconds))


def _label(position):
    return f'S-{position:03d}'


def ensure_layout(conn, count=None):
    """Create the fixed shelf layout once. Safe to call repeatedly/concurrently."""
    count = count or SLOT_COUNT
    known = set(conn.execute(select(shelf_slots.c.position)).scalars())
    now = _stamp()
    for position in range(1, count + 1):
        if position in known:
            continue
        try:
            with conn.begin_nested():
                conn.execute(shelf_slots.insert().values(
                    position=position, label=_label(position), created_at=now))
        except IntegrityError:
            # Another process created this row first; layout is idempotent.
            pass


def ensure_layout_on(engine_=None):
    with (engine_ or engine).begin() as conn:
        ensure_layout(conn)


def _lock_slots(conn):
    # Serializes allocation, signing, reclaiming and reaping. A stable lock
    # order avoids deadlocks between concurrent shelf transactions. The
    # deployment target (PostgreSQL) honours the row locks.
    ensure_layout(conn)
    conn.execute(select(shelf_slots.c.id).order_by(shelf_slots.c.id)
                 .with_for_update())


def _log(conn, actor, action, reference, now):
    conn.execute(audit.insert().values(actor=actor, action=action,
                                       reference=str(reference),
                                       created_at=_stamp(now)))


def _holds_of(conn, reservation_id):
    return conn.execute(
        select(shelf_holds.c.item_index, shelf_holds.c.item_ref,
               shelf_slots.c.position, shelf_slots.c.label)
        .select_from(shelf_holds.join(shelf_slots,
                                      shelf_holds.c.slot_id == shelf_slots.c.id))
        .where(shelf_holds.c.reservation_id == reservation_id)
        .order_by(shelf_holds.c.item_index)
    ).mappings().all()


def view(conn, row):
    holds = _holds_of(conn, row['id'])
    return {
        'id': row['id'],
        'order_no': row['order_no'],
        'request_key': row['active_request_key'],
        'status': row['status'],
        'item_count': row['item_count'],
        'items': row['items'],
        'evidence_id': row['evidence_id'],
        'token': row['token'],
        'start_position': row['start_position'],
        'end_position': row['end_position'],
        'ttl_seconds': row['ttl_seconds'],
        'expires_at': row['expires_at'],
        'signed_at': row['signed_at'],
        'released_at': row['released_at'],
        'created_at': row['created_at'],
        'updated_at': row['updated_at'],
        'slots': [{'position': hold['position'], 'label': hold['label'],
                   'item_index': hold['item_index'], 'item_ref': hold['item_ref']}
                  for hold in holds],
    }


def _find_run(conn, size):
    """Earliest contiguous block of at least ``size`` free slots."""
    slots = conn.execute(select(shelf_slots.c.id, shelf_slots.c.position)
                         .order_by(shelf_slots.c.position)).mappings().all()
    occupied = set(conn.execute(select(shelf_holds.c.slot_id)).scalars())
    free = [slot for slot in slots if slot['id'] not in occupied]
    run: list = []
    previous = None
    for slot in free:
        if previous is not None and slot['position'] == previous + 1:
            run.append(slot)
        else:
            run = [slot]
        previous = slot['position']
        if len(run) == size:
            return run, len(free)
    return None, len(free)


def _release_holds(conn, reservation_id):
    conn.execute(delete(shelf_holds)
                 .where(shelf_holds.c.reservation_id == reservation_id))


def _expire_due(conn, now, reservation_id=None, actor='system'):
    """Lazily retire unsigned reservations whose deadline has passed.

    Deliberately not delegated to the background reaper: every claim and every
    read performs the same sweep, so a stopped reaper cannot strand slots.
    """
    condition = [shelf_reservations.c.status.in_(
                    (ReservationStatus.WAITING, ReservationStatus.HELD)),
                 shelf_reservations.c.expires_at.is_not(None),
                 shelf_reservations.c.expires_at <= _stamp(now)]
    if reservation_id is not None:
        condition.append(shelf_reservations.c.id == reservation_id)
    due = conn.execute(select(shelf_reservations.c.id, shelf_reservations.c.order_no)
                       .where(*condition).order_by(shelf_reservations.c.id)
                       .with_for_update()).mappings().all()
    expired = []
    for row in due:
        count = conn.execute(
            update(shelf_reservations)
            .where(shelf_reservations.c.id == row['id'],
                   shelf_reservations.c.status.in_(
                       (ReservationStatus.WAITING, ReservationStatus.HELD)),
                   shelf_reservations.c.expires_at <= _stamp(now))
            .values(status=ReservationStatus.EXPIRED,
                    released_at=_stamp(now),
                    active_request_key=None, active_order_key=None,
                    updated_at=_stamp(now))).rowcount
        if count != 1:
            continue
        _release_holds(conn, row['id'])
        _log(conn, actor, 'expire_shelf', row['id'], now)
        expired.append(row['id'])
    return expired


def _insert_holds(conn, reservation_id, items, run, now):
    for index, (item, slot) in enumerate(zip(items, run), start=1):
        item_ref = str(item.get('item_id') or index)
        conn.execute(shelf_holds.insert().values(
            reservation_id=reservation_id, slot_id=slot['id'], item_index=index,
            item_ref=item_ref[:120], created_at=_stamp(now)))


def _place(conn, row, run, now):
    conn.execute(update(shelf_reservations)
                 .where(shelf_reservations.c.id == row['id'],
                        shelf_reservations.c.status == ReservationStatus.WAITING)
                 .values(status=ReservationStatus.HELD,
                         start_position=run[0]['position'],
                         end_position=run[-1]['position'],
                         expires_at=_after(now, row['ttl_seconds']),
                         updated_at=_stamp(now)))
    _insert_holds(conn, row['id'], row['items'], run, now)


def _promote_waiting(conn, now):
    """Hand freed contiguous space to queued orders in arrival order."""
    waiting = conn.execute(select(shelf_reservations)
                           .where(shelf_reservations.c.status == ReservationStatus.WAITING)
                           .order_by(shelf_reservations.c.id)
                           .with_for_update()).mappings().all()
    promoted = []
    for row in waiting:
        if row['expires_at'] is not None and row['expires_at'] <= _stamp(now):
            continue
        run, _ = _find_run(conn, row['item_count'])
        if run is None:
            continue
        _place(conn, row, run, now)
        _log(conn, 'system', 'promote_shelf', row['id'], now)
        promoted.append(row['id'])
    return promoted


def _tick(conn, now):
    expired = _expire_due(conn, now)
    promoted = _promote_waiting(conn, now)
    return expired, promoted


def _normalize_items(items):
    if not isinstance(items, list) or not items:
        raise HTTPException(422, '顺序单至少需要一件馆藏')
    normalized = []
    for index, item in enumerate(items, start=1):
        if isinstance(item, str):
            item = {'item_id': item}
        if not isinstance(item, dict):
            raise HTTPException(422, f'顺序单第 {index} 件馆藏格式无效')
        item_id = item.get('item_id', item.get('馆藏件号'))
        title = item.get('title', item.get('题名', ''))
        rank = item.get('rank', item.get('上架顺位', index))
        if not isinstance(item_id, str) or not item_id.strip():
            raise HTTPException(422, f'顺序单第 {index} 件缺少馆藏件号')
        if title is not None and not isinstance(title, str):
            raise HTTPException(422, f'顺序单第 {index} 件题名格式无效')
        if type(rank) is not int:
            rank = index
        normalized.append({'item_id': item_id.strip(), 'title': title or '',
                           'rank': rank})
    return normalized


def _items_from_evidence(conn, evidence_id):
    row = conn.execute(select(evidence.c.id, evidence.c.report)
                       .where(evidence.c.id == evidence_id)).mappings().first()
    if row is None:
        raise HTTPException(404, '找不到该上架顺序单证据')
    for section in row['report'].get('sections', []):
        if section.get('title') == '上架顺序单':
            return _normalize_items(section.get('rows') or [])
    raise HTTPException(422, '该证据没有可预留的上架顺序单')


def _same_items(left, right):
    return [(x.get('item_id'), x.get('title')) for x in left or []] == \
           [(x.get('item_id'), x.get('title')) for x in right]


def _live_by_request(conn, request_key):
    if not request_key:
        return None
    return conn.execute(select(shelf_reservations)
                        .where(shelf_reservations.c.active_request_key == request_key)
                        .with_for_update()).mappings().first()


def _live_by_order(conn, order_no):
    return conn.execute(select(shelf_reservations)
                        .where(shelf_reservations.c.active_order_key == order_no)
                        .with_for_update()).mappings().first()


def _row(conn, identity):
    return conn.execute(select(shelf_reservations)
                        .where(shelf_reservations.c.id == identity)
                        .with_for_update()).mappings().first()


def overview():
    with engine.begin() as conn:
        _lock_slots(conn)
        now = utc_now()
        _tick(conn, now)
        slot_rows = conn.execute(
            select(shelf_slots.c.position, shelf_slots.c.label,
                   shelf_holds.c.item_index, shelf_holds.c.item_ref,
                   shelf_reservations.c.id.label('reservation_id'),
                   shelf_reservations.c.order_no, shelf_reservations.c.status)
            .select_from(shelf_slots
                         .outerjoin(shelf_holds,
                                    shelf_holds.c.slot_id == shelf_slots.c.id)
                         .outerjoin(shelf_reservations,
                                    shelf_reservations.c.id == shelf_holds.c.reservation_id))
            .order_by(shelf_slots.c.position)).mappings().all()
        slots = [{'position': row['position'], 'label': row['label'],
                  'state': row['status'] or 'free',
                  'reservation_id': row['reservation_id'],
                  'order_no': row['order_no'],
                  'item_index': row['item_index'],
                  'item_ref': row['item_ref']} for row in slot_rows]
        reservations = conn.execute(select(shelf_reservations)
                                    .order_by(shelf_reservations.c.id.desc())
                                    .limit(100)).mappings().all()
        views = [view(conn, row) for row in reservations]
        counts = {state: sum(1 for slot in slots if slot['state'] == state)
                  for state in ('free', ReservationStatus.HELD.value,
                                ReservationStatus.SIGNED.value)}
        counts['waiting'] = sum(1 for row in views
                                if row['status'] == ReservationStatus.WAITING)
        return {'slots': slots, 'reservations': views, 'counts': counts,
                'slot_count': len(slots), 'default_ttl_seconds': DEFAULT_TTL_SECONDS}


def reserve(payload, actor='operator'):
    order_no = (payload.get('order_no') or '').strip()
    request_key = (payload.get('request_key') or '').strip() or None
    ttl_seconds = payload.get('ttl_seconds', DEFAULT_TTL_SECONDS)
    evidence_id = payload.get('evidence_id')
    items = payload.get('items')

    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
        raise HTTPException(422, '预留有效期必须是 1 至 604800 秒之间的整数')
    if request_key is not None and not 1 <= len(request_key) <= 80:
        raise HTTPException(422, '预留请求键长度必须为 1 至 80 个字符')
    if evidence_id is not None and type(evidence_id) is not int:
        raise HTTPException(422, '上架顺序单证据编号必须是整数')
    if items is not None and not isinstance(items, list):
        raise HTTPException(422, '顺序单必须是馆藏件数组')
    effective_order = order_no or (f'EV-{evidence_id}' if evidence_id is not None else '')
    if not effective_order:
        raise HTTPException(422, '顺序单号不能为空')
    if len(effective_order) > 64:
        raise HTTPException(422, '顺序单号不能超过 64 个字符')

    def attempt():
        with engine.begin() as conn:
            _lock_slots(conn)
            now = utc_now()
            _tick(conn, now)

            normalized = _normalize_items(items) if items else \
                (_items_from_evidence(conn, evidence_id)
                 if evidence_id is not None else _normalize_items(items))

            existing = _live_by_request(conn, request_key)
            if existing is not None:
                if existing['order_no'] != effective_order:
                    raise HTTPException(409, '预留请求键已被其他顺序单使用')
                return view(conn, existing)

            active = _live_by_order(conn, effective_order)
            if active is not None:
                if _same_items(active['items'] or [], normalized):
                    # Idempotent retry of the same order: never hold twice.
                    return view(conn, active)
                raise HTTPException(409, '该顺序单已有生效中的预留')

            size = len(normalized)
            run, free = _find_run(conn, size)
            if run is None and free < size:
                raise HTTPException(
                    409, f'架位不足：需要 {size} 格，当前仅空闲 {free} 格')
            if run is None:
                status = ReservationStatus.WAITING
            else:
                status = ReservationStatus.HELD
            expires_at = _after(now, ttl_seconds)
            reservation_id = conn.execute(shelf_reservations.insert().values(
                order_no=effective_order, active_request_key=request_key,
                active_order_key=effective_order, status=status,
                item_count=size, items=normalized, evidence_id=evidence_id,
                token=uuid.uuid4().hex,
                start_position=run[0]['position'] if run else None,
                end_position=run[-1]['position'] if run else None,
                ttl_seconds=ttl_seconds, expires_at=expires_at,
                created_at=_stamp(now), updated_at=_stamp(now)
            )).inserted_primary_key[0]
            if run is not None:
                _insert_holds(conn, reservation_id, normalized, run, now)
            _log(conn, actor, 'reserve_shelf', reservation_id, now)
            return view(conn, _row(conn, reservation_id))

    try:
        return attempt()
    except IntegrityError:
        # A concurrent duplicate won the race. The failed transaction left no
        # partial holds; return the winner so retries stay idempotent.
        with engine.begin() as conn:
            _lock_slots(conn)
            existing = _live_by_request(conn, request_key) or \
                _live_by_order(conn, effective_order)
            if existing is None:
                raise HTTPException(409, '预留请求与另一请求冲突，请重试') from None
            return view(conn, existing)


def sign(identity, actor='reviewer'):
    with engine.begin() as conn:
        _lock_slots(conn)
        now = utc_now()
        _tick(conn, now)
        row = _row(conn, identity)
        if row is None:
            raise HTTPException(404, '找不到该架位预留')
        if row['status'] == ReservationStatus.EXPIRED:
            raise HTTPException(409, '预留已过期，不能签署')
        if row['status'] == ReservationStatus.SIGNED:
            raise HTTPException(409, '该预留已经签署')
        if row['status'] != ReservationStatus.HELD:
            raise HTTPException(409, '该预留当前没有可签署的架位')
        count = conn.execute(
            update(shelf_reservations)
            .where(shelf_reservations.c.id == identity,
                   shelf_reservations.c.status == ReservationStatus.HELD,
                   shelf_reservations.c.expires_at > _stamp(now))
            .values(status=ReservationStatus.SIGNED, signed_at=_stamp(now),
                    updated_at=_stamp(now))).rowcount
        if count != 1:
            raise HTTPException(409, '预留已失效，不能签署')
        _log(conn, actor, 'sign_shelf', identity, now)
        return view(conn, _row(conn, identity))


def reclaim(identity, actor='operator'):
    with engine.begin() as conn:
        _lock_slots(conn)
        now = utc_now()
        _tick(conn, now)
        row = _row(conn, identity)
        if row is None:
            raise HTTPException(404, '找不到该架位预留')
        if row['status'] == ReservationStatus.SIGNED:
            raise HTTPException(409, '已签署的架位随顺序单固定，不能回收')
        if row['status'] not in (ReservationStatus.HELD, ReservationStatus.WAITING):
            raise HTTPException(409, '该预留已失效，不能回收')
        count = conn.execute(
            update(shelf_reservations)
            .where(shelf_reservations.c.id == identity,
                   shelf_reservations.c.status.in_(
                       (ReservationStatus.HELD, ReservationStatus.WAITING)))
            .values(status=ReservationStatus.RELEASED, released_at=_stamp(now),
                    active_request_key=None, active_order_key=None,
                    updated_at=_stamp(now))).rowcount
        if count != 1:
            raise HTTPException(409, '该预留已失效，不能回收')
        _release_holds(conn, identity)
        _log(conn, actor, 'reclaim_shelf', identity, now)
        _promote_waiting(conn, now)
        return view(conn, _row(conn, identity))


def reap(actor='system'):
    """Sweep expired holds and promote queued orders."""
    with engine.begin() as conn:
        _lock_slots(conn)
        now = utc_now()
        expired, promoted = _tick(conn, now)
        return {'expired': expired, 'promoted': promoted}
