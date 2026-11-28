from sqlalchemy import (JSON, Column, ForeignKey, Integer, MetaData, String,
                        Table, Text)

schema = MetaData()
users = Table('accounts', schema,
    Column('id', Integer, primary_key=True),
    Column('username', String(40), nullable=False, unique=True),
    Column('password_hash', String(200), nullable=False),
    Column('role', String(20), nullable=False))
cases = Table('business_cases', schema,
    Column('id', Integer, primary_key=True),
    Column('slug', String(64), nullable=False, unique=True),
    Column('title', String(120), nullable=False),
    Column('payload', JSON, nullable=False),
    Column('author', String(40), nullable=False),
    Column('created_at', String(32), nullable=False))
runs = Table('business_runs', schema,
    Column('id', Integer, primary_key=True),
    Column('case_id', ForeignKey('business_cases.id'), nullable=False, index=True),
    Column('status', String(20), nullable=False, index=True),
    Column('owner', String(40), nullable=False),
    Column('attempt_token', String(36)),
    Column('started_at', String(32)),
    Column('finished_at', String(32)),
    Column('created_at', String(32), nullable=False),
    Column('error', Text))
evidence = Table('business_evidence', schema,
    Column('id', Integer, primary_key=True),
    Column('run_id', ForeignKey('business_runs.id'), nullable=False, unique=True),
    Column('report', JSON, nullable=False),
    Column('digest', String(64), nullable=False),
    Column('reviewer', String(40)),
    Column('review_note', String(500)),
    Column('reviewed_at', String(32)))
audit = Table('audit_events', schema,
    Column('id', Integer, primary_key=True),
    Column('actor', String(40), nullable=False),
    Column('action', String(32), nullable=False),
    Column('reference', String(50), nullable=False),
    Column('created_at', String(32), nullable=False))
shelf_slots = Table('shelf_slots', schema,
    Column('id', Integer, primary_key=True),
    Column('position', Integer, nullable=False, unique=True),
    Column('label', String(16), nullable=False, unique=True),
    Column('created_at', String(32), nullable=False))
shelf_reservations = Table('shelf_reservations', schema,
    Column('id', Integer, primary_key=True),
    Column('order_no', String(64), nullable=False, index=True),
    Column('request_key', String(80), index=True),
    # Only one row per request/order may be live at a time; NULLed on expiry or
    # release. PostgreSQL and SQLite both treat NULLs as distinct in unique
    # indexes, so a retried request after expiry opens a fresh reservation.
    Column('active_request_key', String(80), unique=True),
    Column('active_order_key', String(64), unique=True),
    Column('status', String(20), nullable=False, index=True),
    Column('item_count', Integer, nullable=False),
    Column('items', JSON, nullable=False),
    Column('evidence_id', ForeignKey('business_evidence.id'), nullable=True),
    Column('token', String(40), nullable=False, unique=True),
    Column('start_position', Integer),
    Column('end_position', Integer),
    Column('ttl_seconds', Integer, nullable=False),
    Column('expires_at', String(32), index=True),
    Column('signed_at', String(32)),
    Column('released_at', String(32)),
    Column('created_at', String(32), nullable=False),
    Column('updated_at', String(32), nullable=False))
shelf_holds = Table('shelf_holds', schema,
    Column('id', Integer, primary_key=True),
    Column('reservation_id', ForeignKey('shelf_reservations.id'), nullable=False, index=True),
    Column('slot_id', ForeignKey('shelf_slots.id'), nullable=False, unique=True),
    Column('item_index', Integer, nullable=False),
    Column('item_ref', String(120), nullable=False),
    Column('created_at', String(32), nullable=False))
