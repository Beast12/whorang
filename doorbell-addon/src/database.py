"""Database models and operations for the doorbell addon."""

import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import structlog

from .config import settings

logger = structlog.get_logger()


@dataclass
class DoorbellEvent:
    """Doorbell event model."""

    id: Optional[int] = None
    timestamp: Optional[datetime] = None
    image_path: str = ""
    ai_message: Optional[str] = None
    weather_condition: Optional[str] = None
    weather_temperature: Optional[float] = None
    weather_humidity: Optional[float] = None
    faces_detected: Optional[int] = None
    face_data: Optional[str] = None  # JSON string


# Columns returned by all SELECT queries on doorbell_events
_EVENT_COLUMNS = (
    "id, timestamp, image_path, ai_message, "
    "weather_condition, weather_temperature, weather_humidity, "
    "faces_detected, face_data"
)


class DatabaseManager:
    """Database manager for SQLite operations."""

    def __init__(self):
        self.db_path = settings.database_path
        self._init_database()

    def _init_database(self):
        """Initialize the database with required tables."""
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)

        # Keep foreign keys off here so the table-rebuild migration below does
        # not cascade-delete rows it has just moved.
        with sqlite3.connect(self.db_path) as conn:
            # ── Core events table ───────────────────────────────────────────
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS doorbell_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    image_path TEXT NOT NULL,
                    ai_message TEXT,
                    weather_condition TEXT,
                    weather_temperature REAL,
                    weather_humidity REAL,
                    faces_detected INT DEFAULT 0,
                    face_data TEXT
                )
                """
            )
            for col, col_type in [
                ("ai_message", "TEXT"),
                ("weather_condition", "TEXT"),
                ("weather_temperature", "REAL"),
                ("weather_humidity", "REAL"),
                ("faces_detected", "INT DEFAULT 0"),
                ("face_data", "TEXT"),
            ]:
                try:
                    conn.execute(
                        f"ALTER TABLE doorbell_events ADD COLUMN {col} {col_type}"
                    )
                    conn.commit()
                except sqlite3.OperationalError:
                    pass
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_events_timestamp "
                "ON doorbell_events (timestamp)"
            )

            # Normalize legacy naive event timestamps to UTC with an explicit
            # offset, so every reader gets an unambiguous instant and mixed
            # rows sort correctly. The image filename carries the local capture
            # time, which tells us whether a naive row was written in local
            # time (newer releases) or UTC (old SQLite default).
            updates = []
            for row in conn.execute(
                "SELECT id, timestamp, image_path FROM doorbell_events"
            ).fetchall():
                try:
                    normalized = _normalize_event_timestamp(row[1], row[2])
                except (TypeError, ValueError):
                    continue
                if normalized != row[1]:
                    updates.append((normalized, row[0]))
            if updates:
                conn.executemany(
                    "UPDATE doorbell_events SET timestamp = ? WHERE id = ?",
                    updates,
                )
                conn.commit()

            # ── Known persons (no embedding column) ────────────────────────
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS known_persons (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    thumbnail_path TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

            # ── Per-person face embeddings ──────────────────────────────────
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS person_embeddings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    person_id INTEGER NOT NULL
                        REFERENCES known_persons(id) ON DELETE CASCADE,
                    embedding BLOB NOT NULL,
                    thumbnail_path TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

            # ── Unrecognised face crops inbox ───────────────────────────────
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS face_crops (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id INTEGER NOT NULL
                        REFERENCES doorbell_events(id) ON DELETE CASCADE,
                    image_path TEXT NOT NULL,
                    embedding BLOB,
                    dismissed BOOLEAN NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            try:
                conn.execute("ALTER TABLE face_crops ADD COLUMN embedding BLOB")
                conn.commit()
            except sqlite3.OperationalError:
                pass
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_face_crops_dismissed "
                "ON face_crops (dismissed)"
            )
            conn.commit()

            # ── Migration: move embedding column out of known_persons ───────
            # Must run AFTER all three tables above exist (same connection).
            existing_cols = [
                r[1] for r in conn.execute(
                    "PRAGMA table_info(known_persons)"
                ).fetchall()
            ]
            if "embedding" in existing_cols:
                self._migrate_remove_embedding_column(conn)

            # Remove face crops left behind by events deleted before FK
            # cascades were enabled (they made the inbox count disagree).
            orphan_crop_paths = [
                row[0] for row in conn.execute(
                    "SELECT fc.image_path FROM face_crops fc "
                    "WHERE NOT EXISTS ("
                    "SELECT 1 FROM doorbell_events de WHERE de.id = fc.event_id)"
                ).fetchall()
            ]
            conn.execute(
                "DELETE FROM face_crops WHERE NOT EXISTS "
                "(SELECT 1 FROM doorbell_events de WHERE de.id = face_crops.event_id)"
            )
            conn.commit()

        _delete_image_files(orphan_crop_paths)

    def _connect(self) -> sqlite3.Connection:
        """Open a connection with foreign-key cascades enabled."""
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _migrate_remove_embedding_column(self, conn: sqlite3.Connection) -> None:
        """Move embeddings from known_persons into person_embeddings, then drop the column.

        All five DDL/DML statements run inside an explicit transaction so the
        database stays consistent even if the process crashes mid-migration.
        """
        logger.info("Migrating: moving embeddings from known_persons to person_embeddings")
        conn.execute("BEGIN")
        try:
            conn.execute(
                """
                INSERT INTO person_embeddings (person_id, embedding, thumbnail_path, created_at)
                SELECT id, embedding, thumbnail_path, created_at
                FROM known_persons
                WHERE embedding IS NOT NULL
                """
            )
            conn.execute(
                """
                CREATE TABLE known_persons_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    thumbnail_path TEXT,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                "INSERT INTO known_persons_new (id, name, thumbnail_path, created_at) "
                "SELECT id, name, thumbnail_path, created_at FROM known_persons"
            )
            conn.execute("DROP TABLE known_persons")
            conn.execute("ALTER TABLE known_persons_new RENAME TO known_persons")
            conn.commit()
        except Exception:
            conn.execute("ROLLBACK")
            raise
        logger.info("Migration complete: embedding column removed from known_persons")

    def add_doorbell_event(
        self,
        image_path: str,
        ai_message: Optional[str] = None,
        weather_condition: Optional[str] = None,
        weather_temperature: Optional[float] = None,
        weather_humidity: Optional[float] = None,
        faces_detected: Optional[int] = None,
        face_data: Optional[str] = None,
    ) -> DoorbellEvent:
        """Add a new doorbell event."""
        # Store an unambiguous UTC instant; never rely on SQLite's
        # CURRENT_TIMESTAMP or the container's local timezone.
        now = datetime.now(timezone.utc)
        with self._connect() as conn:
            cursor = conn.execute(
                """INSERT INTO doorbell_events
                   (timestamp, image_path, ai_message, weather_condition, weather_temperature,
                    weather_humidity, faces_detected, face_data)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (now.isoformat(), image_path, ai_message, weather_condition, weather_temperature,
                 weather_humidity, faces_detected, face_data),
            )
            event_id = cursor.lastrowid
            conn.commit()

            return DoorbellEvent(
                id=event_id,
                timestamp=now,
                image_path=image_path,
                ai_message=ai_message,
                weather_condition=weather_condition,
                weather_temperature=weather_temperature,
                weather_humidity=weather_humidity,
                faces_detected=faces_detected,
                face_data=face_data,
            )

    def update_event_analysis(
        self,
        event_id: int,
        *,
        weather_condition: Optional[str],
        weather_temperature: Optional[float],
        weather_humidity: Optional[float],
        faces_detected: int,
        face_data: Optional[str],
    ) -> None:
        """Store weather and face results on an event saved earlier."""
        with self._connect() as conn:
            conn.execute(
                """UPDATE doorbell_events
                   SET weather_condition = ?, weather_temperature = ?, weather_humidity = ?,
                       faces_detected = ?, face_data = ?
                   WHERE id = ?""",
                (
                    weather_condition,
                    weather_temperature,
                    weather_humidity,
                    faces_detected,
                    face_data,
                    event_id,
                ),
            )
            conn.commit()

    def add_person(self, name: str) -> int:
        """Add a known person. Returns new person id."""
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO known_persons (name, created_at) VALUES (?, ?)",
                (name, datetime.now().isoformat()),
            )
            conn.commit()
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def get_persons(self) -> List[dict]:
        """Get all known persons."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT id, name, thumbnail_path, created_at FROM known_persons ORDER BY name"
            )
            return [dict(row) for row in cursor.fetchall()]

    def get_person(self, person_id: int) -> Optional[dict]:
        """Get a single person by ID."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT id, name, thumbnail_path, created_at FROM known_persons WHERE id = ?",
                (person_id,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    def update_person_thumbnail(self, person_id: int, path: Optional[str]) -> None:
        """Update thumbnail path for a person (pass None to clear avatar)."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE known_persons SET thumbnail_path = ? WHERE id = ?",
                (path, person_id),
            )
            conn.commit()

    def delete_person(self, person_id: int) -> bool:
        """Delete a known person. Returns True if deleted."""
        with self._connect() as conn:
            deleted = conn.execute(
                "DELETE FROM known_persons WHERE id = ?", (person_id,)
            ).rowcount
            conn.commit()
            return deleted > 0

    def rename_person(self, person_id: int, name: str) -> bool:
        """Rename a known person. Returns True if found."""
        with self._connect() as conn:
            updated = conn.execute(
                "UPDATE known_persons SET name = ? WHERE id = ?",
                (name, person_id),
            ).rowcount
            conn.commit()
        return updated > 0

    # ── Person embeddings ──────────────────────────────────────────────────────

    def add_person_embedding(
        self, person_id: int, embedding_bytes: bytes, thumbnail_path: Optional[str]
    ) -> int:
        """Insert a face embedding for a person. Returns new embedding id."""
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO person_embeddings (person_id, embedding, thumbnail_path, created_at) "
                "VALUES (?, ?, ?, ?)",
                (person_id, embedding_bytes, thumbnail_path, datetime.now().isoformat()),
            )
            conn.commit()
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def update_person_embedding_thumbnail(self, emb_id: int, thumbnail_path: Optional[str]) -> None:
        """Set the thumbnail path for a person_embeddings row (pass None to clear)."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE person_embeddings SET thumbnail_path = ? WHERE id = ?",
                (thumbnail_path, emb_id),
            )
            conn.commit()

    def delete_person_embedding(self, emb_id: int) -> bool:
        """Delete one embedding. Returns True if deleted."""
        with self._connect() as conn:
            deleted = conn.execute(
                "DELETE FROM person_embeddings WHERE id = ?", (emb_id,)
            ).rowcount
            conn.commit()
        return deleted > 0

    def get_person_embeddings(self, person_id: int) -> List[dict]:
        """Get all embeddings for a person, ordered by id ASC."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT id, person_id, thumbnail_path, created_at "
                "FROM person_embeddings WHERE person_id = ? ORDER BY id ASC",
                (person_id,),
            )
            return [dict(row) for row in cursor.fetchall()]

    def get_all_embeddings(self) -> List[dict]:
        """Get all embeddings with their person name (for cache rebuild)."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT pe.id, pe.person_id, kp.name, pe.embedding "
                "FROM person_embeddings pe "
                "JOIN known_persons kp ON pe.person_id = kp.id"
            )
            return [dict(row) for row in cursor.fetchall()]

    def get_person_embedding_vectors(self, person_id: int) -> List[bytes]:
        """Get raw serialized embeddings for a person (for sample matching)."""
        with self._connect() as conn:
            cursor = conn.execute(
                "SELECT embedding FROM person_embeddings "
                "WHERE person_id = ? ORDER BY id ASC",
                (person_id,),
            )
            return [row[0] for row in cursor.fetchall()]

    # ── Face crops inbox ───────────────────────────────────────────────────────

    def add_face_crop(
        self,
        event_id: int,
        image_path: str,
        embedding: Optional[bytes] = None,
    ) -> int:
        """Insert an unrecognised face crop. Returns new crop id."""
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO face_crops "
                "(event_id, image_path, embedding, created_at) VALUES (?, ?, ?, ?)",
                (event_id, image_path, embedding, datetime.now().isoformat()),
            )
            conn.commit()
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def dismiss_face_crop(self, crop_id: int) -> bool:
        """Mark a face crop as dismissed. Returns True if found and updated."""
        with self._connect() as conn:
            updated = conn.execute(
                "UPDATE face_crops SET dismissed = 1 WHERE id = ?", (crop_id,)
            ).rowcount
            conn.commit()
        return updated > 0

    def dismiss_face_crops(self, crop_ids: List[int]) -> int:
        """Dismiss multiple face crops. Returns number newly dismissed."""
        if not crop_ids:
            return 0
        placeholders = ",".join("?" * len(crop_ids))
        with self._connect() as conn:
            updated = conn.execute(
                f"UPDATE face_crops SET dismissed = 1 "
                f"WHERE id IN ({placeholders}) AND dismissed = 0",
                crop_ids,
            ).rowcount
            conn.commit()
        return updated

    def get_face_crops(self, dismissed: bool = False) -> List[dict]:
        """Get face crops with event timestamp (JOIN doorbell_events)."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT fc.id, fc.event_id, fc.image_path, fc.dismissed, "
                "fc.created_at, de.timestamp as event_timestamp "
                "FROM face_crops fc "
                "JOIN doorbell_events de ON fc.event_id = de.id "
                "WHERE fc.dismissed = ? "
                "ORDER BY fc.created_at DESC",
                (1 if dismissed else 0,),
            )
            return [dict(row) for row in cursor.fetchall()]

    def get_face_crop(self, crop_id: int) -> Optional[dict]:
        """Get a single face crop by id (includes stored embedding if any)."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                "SELECT fc.id, fc.event_id, fc.image_path, fc.embedding, "
                "fc.dismissed, fc.created_at, de.timestamp as event_timestamp "
                "FROM face_crops fc "
                "JOIN doorbell_events de ON fc.event_id = de.id "
                "WHERE fc.id = ?",
                (crop_id,),
            )
            row = cursor.fetchone()
            return dict(row) if row else None

    def get_face_crop_count(self, dismissed: bool = False) -> int:
        """Return count of face crops matching dismissed flag."""
        with self._connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM face_crops fc "
                "JOIN doorbell_events de ON fc.event_id = de.id "
                "WHERE fc.dismissed = ?",
                (1 if dismissed else 0,),
            ).fetchone()[0]

    def get_doorbell_events(
        self, limit: int = 100, offset: int = 0
    ) -> List[DoorbellEvent]:
        """Get doorbell events with pagination."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                f"SELECT {_EVENT_COLUMNS} FROM doorbell_events"
                " ORDER BY timestamp DESC LIMIT ? OFFSET ?",
                (limit, offset),
            )
            return [_row_to_event(row) for row in cursor.fetchall()]

    def get_doorbell_event(self, event_id: int) -> Optional[DoorbellEvent]:
        """Get a single doorbell event by ID."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                f"SELECT {_EVENT_COLUMNS} FROM doorbell_events WHERE id = ?",
                (event_id,),
            )
            row = cursor.fetchone()
            return _row_to_event(row) if row else None

    def get_event_count(self) -> int:
        """Return total number of doorbell events (fast COUNT query)."""
        with self._connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM doorbell_events"
            ).fetchone()[0]

    def get_today_event_count(self) -> int:
        """Return number of doorbell events recorded today (since midnight local time)."""
        today_midnight = (
            datetime.now()
            .astimezone()
            .replace(hour=0, minute=0, second=0, microsecond=0)
        )
        threshold = today_midnight.astimezone(timezone.utc).isoformat()
        with self._connect() as conn:
            return conn.execute(
                "SELECT COUNT(*) FROM doorbell_events WHERE timestamp >= ?",
                (threshold,),
            ).fetchone()[0]

    def get_last_event(self) -> Optional[DoorbellEvent]:
        """Return the most recent doorbell event."""
        with self._connect() as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(
                f"SELECT {_EVENT_COLUMNS} FROM doorbell_events"
                " ORDER BY timestamp DESC LIMIT 1"
            )
            row = cursor.fetchone()
            return _row_to_event(row) if row else None

    def update_event_comment(self, event_id: int, comment: Optional[str]) -> None:
        """Update the comment/ai_message for an event."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE doorbell_events SET ai_message = ? WHERE id = ?",
                (comment, event_id),
            )
            conn.commit()

    def cleanup_old_events(self) -> int:
        """Clean up old events based on retention policy. Returns deleted count."""
        cutoff_date = datetime.now(timezone.utc) - timedelta(days=settings.retention_days)

        with self._connect() as conn:
            cursor = conn.execute(
                "SELECT image_path FROM doorbell_events WHERE timestamp < ?",
                (cutoff_date.isoformat(),),
            )
            image_paths = [row[0] for row in cursor.fetchall()]
            public_paths = []
            if settings.public_image_path:
                for image_path in image_paths:
                    candidate = os.path.join(
                        settings.public_image_path, os.path.basename(image_path)
                    )
                    if os.path.isfile(candidate):
                        public_paths.append(candidate)
            crop_paths = [
                row[0] for row in conn.execute(
                    "SELECT fc.image_path FROM face_crops fc "
                    "JOIN doorbell_events de ON fc.event_id = de.id "
                    "WHERE de.timestamp < ?",
                    (cutoff_date.isoformat(),),
                ).fetchall()
            ]

            deleted_count = conn.execute(
                "DELETE FROM doorbell_events WHERE timestamp < ?",
                (cutoff_date.isoformat(),),
            ).rowcount
            conn.commit()

        _delete_image_files(image_paths + crop_paths + public_paths)
        return deleted_count

    def delete_events(self, event_ids: List[int]) -> int:
        """Delete multiple events by their IDs and associated image files."""
        if not event_ids:
            return 0

        placeholders = ",".join("?" * len(event_ids))
        with self._connect() as conn:
            cursor = conn.execute(
                f"SELECT image_path FROM doorbell_events WHERE id IN ({placeholders})",
                event_ids,
            )
            image_paths = [row[0] for row in cursor.fetchall()]
            crop_paths = [
                row[0] for row in conn.execute(
                    f"SELECT image_path FROM face_crops "
                    f"WHERE event_id IN ({placeholders})",
                    event_ids,
                ).fetchall()
            ]

            deleted_count = conn.execute(
                f"DELETE FROM doorbell_events WHERE id IN ({placeholders})",
                event_ids,
            ).rowcount
            conn.commit()

        _delete_image_files(image_paths + crop_paths)
        return deleted_count


# ── Module-level helpers ──────────────────────────────────────────────────────


def _normalize_event_timestamp(value: str, image_path: Optional[str]) -> str:
    ts = datetime.fromisoformat(value)
    if ts.tzinfo is None:
        local_candidate = ts.astimezone(timezone.utc)
        utc_candidate = ts.replace(tzinfo=timezone.utc)
        filename = os.path.basename(image_path or "")
        if filename.startswith("doorbell_") and filename.endswith(".jpg"):
            try:
                captured_local = datetime.strptime(
                    filename[len("doorbell_"):-len(".jpg")],
                    "%Y%m%d_%H%M%S_%f",
                ).astimezone(timezone.utc)
                if abs((utc_candidate - captured_local).total_seconds()) < abs(
                    (local_candidate - captured_local).total_seconds()
                ):
                    return utc_candidate.isoformat()
            except ValueError:
                pass
        return local_candidate.isoformat()
    return ts.astimezone(timezone.utc).isoformat()


def _row_to_event(row: sqlite3.Row) -> DoorbellEvent:
    timestamp = datetime.fromisoformat(row["timestamp"])
    if timestamp.tzinfo is None:
        timestamp = timestamp.astimezone(timezone.utc)
    return DoorbellEvent(
        id=row["id"],
        timestamp=timestamp,
        image_path=row["image_path"],
        ai_message=row["ai_message"],
        weather_condition=row["weather_condition"],
        weather_temperature=row["weather_temperature"],
        weather_humidity=row["weather_humidity"],
        faces_detected=row["faces_detected"],
        face_data=row["face_data"],
    )


def _delete_image_files(image_paths: List[str]) -> None:
    for image_path in image_paths:
        try:
            os.remove(image_path)
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.error("Error deleting image", path=image_path, error=str(e))


# Global database instance
db = DatabaseManager()
