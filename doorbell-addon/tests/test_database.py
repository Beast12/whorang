"""Tests for database.py — new tables, migration, and CRUD methods."""
import io
import os
import sqlite3
import pytest
from unittest.mock import patch, MagicMock


def make_db(tmp_path):
    """Create a fresh DatabaseManager with a temp database."""
    import src.config as config_mod
    import src.database as db_mod
    # database_path = storage_path + "/database/doorbell.db"
    db_dir = str(tmp_path / "database")
    os.makedirs(db_dir, exist_ok=True)
    with patch.object(config_mod.settings, 'storage_path', str(tmp_path)):
        with patch.object(db_mod, 'settings', config_mod.settings):
            manager = db_mod.DatabaseManager()
    return manager


def test_fresh_db_creates_person_embeddings_table(tmp_path):
    """person_embeddings table must exist after init."""
    mgr = make_db(tmp_path)
    with sqlite3.connect(mgr.db_path) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()]
    assert "person_embeddings" in tables


def test_fresh_db_creates_face_crops_table(tmp_path):
    """face_crops table must exist after init."""
    mgr = make_db(tmp_path)
    with sqlite3.connect(mgr.db_path) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()]
    assert "face_crops" in tables


def test_fresh_db_known_persons_has_no_embedding_column(tmp_path):
    """Fresh known_persons table must NOT have an embedding column."""
    mgr = make_db(tmp_path)
    with sqlite3.connect(mgr.db_path) as conn:
        cols = [r[1] for r in conn.execute(
            "PRAGMA table_info(known_persons)"
        ).fetchall()]
    assert "embedding" not in cols


def test_migration_copies_embedding_to_person_embeddings(tmp_path):
    """Migration must move existing embeddings to person_embeddings."""
    import src.config as config_mod
    import src.database as db_mod
    # database_path = storage_path + "/database/doorbell.db"
    db_dir = str(tmp_path / "database")
    os.makedirs(db_dir, exist_ok=True)
    db_file = str(tmp_path / "database" / "doorbell.db")

    # Create OLD schema manually
    with sqlite3.connect(db_file) as conn:
        conn.execute("""
            CREATE TABLE known_persons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                embedding BLOB NOT NULL,
                thumbnail_path TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE doorbell_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                image_path TEXT NOT NULL,
                ai_message TEXT, weather_condition TEXT,
                weather_temperature REAL, weather_humidity REAL,
                faces_detected INT DEFAULT 0, face_data TEXT
            )
        """)
        # Use raw bytes to simulate a serialised embedding (numpy not required)
        fake_embedding = bytes([0x01, 0x02, 0x03, 0x04])
        conn.execute(
            "INSERT INTO known_persons (name, embedding, thumbnail_path) VALUES (?, ?, ?)",
            ("Alice", fake_embedding, "/data/persons/1.jpg")
        )
        conn.commit()

    with patch.object(config_mod.settings, 'storage_path', str(tmp_path)):
        with patch.object(db_mod, 'settings', config_mod.settings):
            manager = db_mod.DatabaseManager()

    # embedding column must be gone
    with sqlite3.connect(db_file) as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(known_persons)").fetchall()]
        assert "embedding" not in cols
        # embedding must be in person_embeddings
        rows = conn.execute("SELECT person_id, embedding FROM person_embeddings").fetchall()
    assert len(rows) == 1
    assert rows[0][0] == 1  # person_id preserved


# ── Helpers ────────────────────────────────────────────────────────────────

def _make_embedding_bytes():
    import numpy as np
    buf = io.BytesIO()
    np.save(buf, np.array([0.1, 0.2, 0.3], dtype="float32"))
    return buf.getvalue()


# ── add_person (new signature) ─────────────────────────────────────────────

def test_add_person_returns_int(tmp_path):
    """add_person(name) must return integer person_id."""
    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    assert isinstance(pid, int)
    assert pid > 0


def test_add_person_stores_no_embedding(tmp_path):
    """add_person must NOT insert into person_embeddings."""
    mgr = make_db(tmp_path)
    mgr.add_person("Alice")
    with sqlite3.connect(mgr.db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM person_embeddings").fetchone()[0]
    assert count == 0


# ── add_person_embedding ───────────────────────────────────────────────────

def test_add_person_embedding_returns_id(tmp_path):
    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    emb_id = mgr.add_person_embedding(pid, _make_embedding_bytes(), None)
    assert isinstance(emb_id, int)


def test_add_person_embedding_stores_embedding(tmp_path):
    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    emb_bytes = _make_embedding_bytes()
    mgr.add_person_embedding(pid, emb_bytes, "/persons/1_1.jpg")
    with sqlite3.connect(mgr.db_path) as conn:
        row = conn.execute(
            "SELECT person_id, embedding, thumbnail_path FROM person_embeddings"
        ).fetchone()
    assert row[0] == pid
    assert row[1] == emb_bytes
    assert row[2] == "/persons/1_1.jpg"


# ── update_person_embedding_thumbnail ─────────────────────────────────────

def test_update_person_embedding_thumbnail(tmp_path):
    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    emb_id = mgr.add_person_embedding(pid, _make_embedding_bytes(), None)
    mgr.update_person_embedding_thumbnail(emb_id, "/persons/1_1.jpg")
    with sqlite3.connect(mgr.db_path) as conn:
        path = conn.execute(
            "SELECT thumbnail_path FROM person_embeddings WHERE id=?", (emb_id,)
        ).fetchone()[0]
    assert path == "/persons/1_1.jpg"


# ── delete_person_embedding ────────────────────────────────────────────────

def test_delete_person_embedding(tmp_path):
    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    emb_id = mgr.add_person_embedding(pid, _make_embedding_bytes(), None)
    assert mgr.delete_person_embedding(emb_id) is True
    with sqlite3.connect(mgr.db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM person_embeddings").fetchone()[0]
    assert count == 0


def test_delete_person_embedding_missing_returns_false(tmp_path):
    mgr = make_db(tmp_path)
    assert mgr.delete_person_embedding(9999) is False


# ── get_person_embeddings ──────────────────────────────────────────────────

def test_get_person_embeddings_returns_list(tmp_path):
    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    mgr.add_person_embedding(pid, _make_embedding_bytes(), "/p/1_1.jpg")
    mgr.add_person_embedding(pid, _make_embedding_bytes(), "/p/1_2.jpg")
    rows = mgr.get_person_embeddings(pid)
    assert len(rows) == 2
    assert rows[0]["person_id"] == pid


# ── get_all_embeddings ─────────────────────────────────────────────────────

def test_get_all_embeddings_includes_person_name(tmp_path):
    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    mgr.add_person_embedding(pid, _make_embedding_bytes(), None)
    rows = mgr.get_all_embeddings()
    assert len(rows) == 1
    assert rows[0]["name"] == "Alice"
    assert rows[0]["person_id"] == pid
    assert "embedding" in rows[0]


# ── update_person_thumbnail (Optional[str]) ────────────────────────────────

def test_update_person_thumbnail_accepts_none(tmp_path):
    """update_person_thumbnail must accept None (avatar reset)."""
    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    mgr.update_person_thumbnail(pid, None)  # must not raise
    with sqlite3.connect(mgr.db_path) as conn:
        val = conn.execute(
            "SELECT thumbnail_path FROM known_persons WHERE id=?", (pid,)
        ).fetchone()[0]
    assert val is None


# ── Explicit UTC-aware timestamps ──────────────────────────────────────────
#
# Regression: naive timestamps interpreted in the container's local timezone
# showed up behind by the local UTC offset in the web UI and HA sensor.
# Events now store an unambiguous UTC ISO string; legacy naive rows are
# normalized to UTC on startup.

def test_add_doorbell_event_stores_explicit_utc_timestamp(tmp_path):
    import src.database as db_mod
    from datetime import datetime, timezone

    mgr = make_db(tmp_path)
    sentinel = datetime(2030, 6, 15, 9, 30, 0, tzinfo=timezone.utc)
    with patch.object(db_mod, 'datetime', MagicMock(now=MagicMock(return_value=sentinel))):
        event = mgr.add_doorbell_event(image_path="/img/test.jpg")

    assert event.timestamp == sentinel
    with sqlite3.connect(mgr.db_path) as conn:
        row = conn.execute(
            "SELECT timestamp FROM doorbell_events WHERE id = ?", (event.id,)
        ).fetchone()
    stored = datetime.fromisoformat(row[0])
    assert stored.tzinfo is not None
    assert stored.astimezone(timezone.utc) == sentinel


def _make_legacy_db(tmp_path, timestamp, image_path):
    import src.config as config_mod
    import src.database as db_mod

    db_dir = tmp_path / "database"
    db_dir.mkdir()
    db_file = db_dir / "doorbell.db"
    with sqlite3.connect(db_file) as conn:
        conn.execute(
            "CREATE TABLE doorbell_events ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TIMESTAMP, "
            "image_path TEXT NOT NULL, ai_message TEXT, weather_condition TEXT, "
            "weather_temperature REAL, weather_humidity REAL, "
            "faces_detected INT DEFAULT 0, face_data TEXT)"
        )
        conn.execute(
            "INSERT INTO doorbell_events (timestamp, image_path) VALUES (?, ?)",
            (timestamp, image_path),
        )
        conn.commit()

    with patch.object(config_mod.settings, 'storage_path', str(tmp_path)):
        with patch.object(db_mod, 'settings', config_mod.settings):
            return db_mod.DatabaseManager()


def test_init_normalizes_legacy_naive_event_timestamps(tmp_path):
    from datetime import datetime, timezone

    manager = _make_legacy_db(tmp_path, "2026-12-21T15:31:00", "/img/test.jpg")
    event = manager.get_last_event()
    assert event.timestamp.tzinfo is not None
    assert event.timestamp.astimezone(timezone.utc) == (
        datetime(2026, 12, 21, 15, 31, 0).astimezone(timezone.utc)
    )


def test_init_detects_legacy_utc_timestamp_from_image_filename(tmp_path):
    from datetime import datetime, timezone

    captured_utc = datetime(2026, 12, 21, 14, 31, 0, tzinfo=timezone.utc)
    filename = "doorbell_" + captured_utc.astimezone().strftime(
        "%Y%m%d_%H%M%S_000000"
    ) + ".jpg"
    manager = _make_legacy_db(
        tmp_path,
        captured_utc.replace(tzinfo=None).isoformat(),
        f"/images/{filename}",
    )
    event = manager.get_last_event()
    assert event.timestamp == captured_utc


def test_add_person_stores_explicit_local_created_at(tmp_path):
    import src.database as db_mod
    from datetime import datetime

    mgr = make_db(tmp_path)
    sentinel = datetime(2030, 6, 15, 9, 30, 0)
    with patch.object(db_mod, 'datetime', MagicMock(now=MagicMock(return_value=sentinel))):
        pid = mgr.add_person("Alice")

    with sqlite3.connect(mgr.db_path) as conn:
        row = conn.execute(
            "SELECT created_at FROM known_persons WHERE id = ?", (pid,)
        ).fetchone()
    assert datetime.fromisoformat(row[0]) == sentinel


def test_add_person_embedding_stores_explicit_local_created_at(tmp_path):
    import src.database as db_mod
    from datetime import datetime

    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    sentinel = datetime(2030, 6, 15, 9, 30, 0)
    with patch.object(db_mod, 'datetime', MagicMock(now=MagicMock(return_value=sentinel))):
        emb_id = mgr.add_person_embedding(pid, _make_embedding_bytes(), None)

    with sqlite3.connect(mgr.db_path) as conn:
        row = conn.execute(
            "SELECT created_at FROM person_embeddings WHERE id = ?", (emb_id,)
        ).fetchone()
    assert datetime.fromisoformat(row[0]) == sentinel


def test_add_face_crop_stores_explicit_local_created_at(tmp_path):
    import src.database as db_mod
    from datetime import datetime

    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg")
    sentinel = datetime(2030, 6, 15, 9, 30, 0)
    with patch.object(db_mod, 'datetime', MagicMock(now=MagicMock(return_value=sentinel))):
        crop_id = mgr.add_face_crop(event.id, "/face_crops/42_0.jpg")

    with sqlite3.connect(mgr.db_path) as conn:
        row = conn.execute(
            "SELECT created_at FROM face_crops WHERE id = ?", (crop_id,)
        ).fetchone()
    assert datetime.fromisoformat(row[0]) == sentinel


# ── face_crops CRUD ────────────────────────────────────────────────────────

def test_add_face_crop(tmp_path):
    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg")
    crop_id = mgr.add_face_crop(event.id, "/face_crops/42_0.jpg")
    assert isinstance(crop_id, int)


def test_get_face_crops_default_dismissed_false(tmp_path):
    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg")
    mgr.add_face_crop(event.id, "/face_crops/42_0.jpg")
    crops = mgr.get_face_crops(dismissed=False)
    assert len(crops) == 1
    assert crops[0]["dismissed"] == 0


def test_get_face_crops_dismissed_not_returned_by_default(tmp_path):
    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg")
    crop_id = mgr.add_face_crop(event.id, "/face_crops/42_0.jpg")
    mgr.dismiss_face_crop(crop_id)
    crops = mgr.get_face_crops(dismissed=False)
    assert len(crops) == 0


def test_get_face_crops_includes_event_timestamp(tmp_path):
    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg")
    mgr.add_face_crop(event.id, "/face_crops/42_0.jpg")
    crops = mgr.get_face_crops()
    assert "event_timestamp" in crops[0]


def test_get_face_crop_count(tmp_path):
    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg")
    mgr.add_face_crop(event.id, "/face_crops/42_0.jpg")
    mgr.add_face_crop(event.id, "/face_crops/42_1.jpg")
    assert mgr.get_face_crop_count(dismissed=False) == 2


def test_dismiss_face_crop(tmp_path):
    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg")
    crop_id = mgr.add_face_crop(event.id, "/face_crops/42_0.jpg")
    mgr.dismiss_face_crop(crop_id)
    crops = mgr.get_face_crops(dismissed=True)
    assert len(crops) == 1
    assert crops[0]["dismissed"] == 1


# ── Face recognition cleanup / embedding storage ───────────────────────────

def test_delete_person_cascades_person_embeddings(tmp_path):
    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    mgr.add_person_embedding(pid, _make_embedding_bytes(), None)
    assert mgr.delete_person(pid) is True
    with sqlite3.connect(mgr.db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM person_embeddings").fetchone()[0]
    assert count == 0


def test_delete_events_cascades_face_crops_and_deletes_files(tmp_path):
    mgr = make_db(tmp_path)
    img = tmp_path / "event.jpg"
    crop_img = tmp_path / "crop.jpg"
    img.write_bytes(b"img")
    crop_img.write_bytes(b"crop")
    event = mgr.add_doorbell_event(image_path=str(img))
    mgr.add_face_crop(event.id, str(crop_img))

    assert mgr.delete_events([event.id]) == 1
    assert not img.exists()
    assert not crop_img.exists()
    with sqlite3.connect(mgr.db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM face_crops").fetchone()[0]
    assert count == 0


def test_cleanup_old_events_removes_crops_and_files(tmp_path):
    from datetime import datetime, timedelta, timezone

    mgr = make_db(tmp_path)
    img = tmp_path / "old.jpg"
    crop_img = tmp_path / "old_crop.jpg"
    img.write_bytes(b"img")
    crop_img.write_bytes(b"crop")
    event = mgr.add_doorbell_event(image_path=str(img))
    mgr.add_face_crop(event.id, str(crop_img))
    old_ts = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    with sqlite3.connect(mgr.db_path) as conn:
        conn.execute(
            "UPDATE doorbell_events SET timestamp = ? WHERE id = ?",
            (old_ts, event.id),
        )
        conn.commit()

    assert mgr.cleanup_old_events() == 1
    assert not img.exists()
    assert not crop_img.exists()
    with sqlite3.connect(mgr.db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM face_crops").fetchone()[0]
    assert count == 0


def test_cleanup_old_events_removes_public_copy(tmp_path):
    import src.database as db_mod
    from datetime import datetime, timedelta, timezone

    mgr = make_db(tmp_path)
    public_dir = tmp_path / "www"
    public_dir.mkdir()
    img = tmp_path / "old.jpg"
    public_copy = public_dir / "old.jpg"
    new_img = tmp_path / "new.jpg"
    for f in (img, public_copy, new_img):
        f.write_bytes(b"img")
    old_event = mgr.add_doorbell_event(image_path=str(img))
    mgr.add_doorbell_event(image_path=str(new_img))
    old_ts = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    with sqlite3.connect(mgr.db_path) as conn:
        conn.execute(
            "UPDATE doorbell_events SET timestamp = ? WHERE id = ?",
            (old_ts, old_event.id),
        )
        conn.commit()

    with patch.object(db_mod.settings, "public_image_path", str(public_dir)):
        assert mgr.cleanup_old_events() == 1
    assert not img.exists()
    assert not public_copy.exists()
    assert new_img.exists()


def test_face_crop_stores_and_returns_embedding(tmp_path):
    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg")
    emb = _make_embedding_bytes()
    crop_id = mgr.add_face_crop(event.id, "/face_crops/1_0.jpg", embedding=emb)
    crop = mgr.get_face_crop(crop_id)
    assert crop["embedding"] == emb


def test_get_person_embedding_vectors(tmp_path):
    mgr = make_db(tmp_path)
    pid = mgr.add_person("Alice")
    emb = _make_embedding_bytes()
    mgr.add_person_embedding(pid, emb, None)
    assert mgr.get_person_embedding_vectors(pid) == [emb]


def test_dismiss_face_crops_bulk(tmp_path):
    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg")
    c1 = mgr.add_face_crop(event.id, "/face_crops/1.jpg")
    c2 = mgr.add_face_crop(event.id, "/face_crops/2.jpg")
    assert mgr.dismiss_face_crops([c1, c2, 999]) == 2
    assert mgr.get_face_crop_count(dismissed=False) == 0
    assert mgr.get_face_crop_count(dismissed=True) == 2


def test_update_event_analysis(tmp_path):
    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg", ai_message="Hi")
    mgr.update_event_analysis(
        event.id,
        weather_condition="sunny",
        weather_temperature=21.5,
        weather_humidity=44.0,
        faces_detected=1,
        face_data='[{"name": "Alice"}]',
    )
    stored = mgr.get_doorbell_event(event.id)
    assert stored.ai_message == "Hi"
    assert stored.weather_condition == "sunny"
    assert stored.weather_temperature == 21.5
    assert stored.weather_humidity == 44.0
    assert stored.faces_detected == 1
    assert stored.face_data == '[{"name": "Alice"}]'


def test_orphaned_face_crops_ignored_and_cleaned_on_init(tmp_path):
    mgr = make_db(tmp_path)
    event = mgr.add_doorbell_event(image_path="/img/test.jpg")
    crop_img = tmp_path / "orphan.jpg"
    crop_img.write_bytes(b"crop")
    mgr.add_face_crop(event.id, str(crop_img))
    # Simulate a legacy orphan: delete event without FK cascade.
    with sqlite3.connect(mgr.db_path) as conn:
        conn.execute("DELETE FROM doorbell_events WHERE id = ?", (event.id,))
        conn.commit()

    assert mgr.get_face_crop_count(dismissed=False) == 0
    assert mgr.get_face_crops(dismissed=False) == []

    mgr2 = make_db(tmp_path)
    with sqlite3.connect(mgr2.db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM face_crops").fetchone()[0]
    assert count == 0
    assert not crop_img.exists()
