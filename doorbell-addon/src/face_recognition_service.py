"""Optional face recognition service using InsightFace."""

import asyncio
import io
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import structlog

from .config import settings
from .database import db

logger = structlog.get_logger()

# Uploaded images must contain at least one reasonably clear face.
_MIN_FACE_SIDE = 32
_MIN_DET_SCORE = 0.4


@dataclass
class FaceResult:
    """Raw face detection result."""

    bbox: tuple  # (x, y, w, h)
    embedding: Any  # np.ndarray
    det_score: float


@dataclass
class IdentifiedFace:
    """Face matched against known persons."""

    bbox: tuple
    name: str        # person name or "Unknown"
    score: float     # cosine similarity (0.0 for Unknown)
    det_score: float
    person_id: Optional[int] = None  # None for Unknown


def serialize_embedding(embedding: Any) -> bytes:
    """Serialize a face embedding for SQLite storage."""
    import numpy as np

    buf = io.BytesIO()
    np.save(buf, np.asarray(embedding, dtype=np.float32), allow_pickle=False)
    return buf.getvalue()


def load_embedding(data: bytes) -> Any:
    """Load a serialized face embedding from SQLite."""
    import numpy as np

    return np.load(io.BytesIO(data), allow_pickle=False)


def is_usable_face(face: FaceResult) -> bool:
    """Reject tiny or low-confidence detections before storing a sample."""
    _x, _y, w, h = face.bbox
    return (
        min(int(w), int(h)) >= _MIN_FACE_SIDE
        and float(face.det_score) >= _MIN_DET_SCORE
    )


def face_quality_score(face: FaceResult) -> float:
    """Prefer larger, clearer foreground faces over background detections."""
    _x, _y, w, h = face.bbox
    return float(face.det_score) * float(max(1, w * h))


def pick_best_face(faces: List[FaceResult]) -> FaceResult:
    """Pick the highest-quality detected face."""
    return max(faces, key=face_quality_score)


def _normalize(vector: Any) -> Optional[Any]:
    import numpy as np

    arr = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if not np.isfinite(norm) or norm <= 1e-10:
        return None
    return arr / norm


def pick_face_for_person(
    faces: List[FaceResult], known_embeddings: List[Any]
) -> FaceResult:
    """Pick the face matching an existing person when a photo has several faces.

    Falls back to the best-quality face when the person has no samples yet or
    none of the detected faces can be normalized.
    """
    if len(faces) <= 1 or not known_embeddings:
        return pick_best_face(faces)

    import numpy as np

    known_norms = [n for n in (_normalize(e) for e in known_embeddings) if n is not None]
    if not known_norms:
        return pick_best_face(faces)

    best_face = None
    best_score = None
    for face in faces:
        face_norm = _normalize(face.embedding)
        if face_norm is None:
            continue
        score = float(np.max(np.stack(known_norms) @ face_norm))
        if best_score is None or score > best_score:
            best_score = score
            best_face = face
    return best_face or pick_best_face(faces)


class FaceRecognitionService:
    """Singleton service for face detection and recognition."""

    def __init__(self):
        self._model = None
        self._ready = False
        self._loading = False
        self._load_error: Optional[str] = None
        self._loaded_model_name: Optional[str] = None
        self._load_lock: Optional[asyncio.Lock] = None
        self._embeddings_cache: Dict[int, Any] = {}  # {embedding_id: (person_id, name, emb)}
        self._normalized_embeddings: Dict[int, Any] = {}

    def is_ready(self) -> bool:
        return self._ready

    def is_loading(self) -> bool:
        return bool(getattr(self, "_loading", False))

    def load_error(self) -> Optional[str]:
        return getattr(self, "_load_error", None)

    def get_status(self) -> dict:
        return {
            "ready": bool(self._ready),
            "loading": self.is_loading(),
            "error": self.load_error(),
            "loaded_model": getattr(self, "_loaded_model_name", None),
        }

    def _get_load_lock(self) -> asyncio.Lock:
        if self._load_lock is None:
            self._load_lock = asyncio.Lock()
        return self._load_lock

    async def initialize(self) -> None:
        """Load the InsightFace model in a thread pool (non-blocking startup).

        Reloads when the configured model changed, and keeps the previous model
        usable if a reload fails.
        """
        async with self._get_load_lock():
            target_model = settings.face_recognition_model
            if (
                self._ready
                and self._model is not None
                and self._loaded_model_name == target_model
            ):
                return
            self._loading = True
            self._load_error = None
            try:
                await asyncio.to_thread(self._load_model, target_model)
                await asyncio.to_thread(self._refresh_embeddings_cache_sync)
                self._loaded_model_name = target_model
                self._ready = True
                self._load_error = None
                logger.info("Face recognition model loaded", model=target_model)
            except Exception as e:
                self._load_error = str(e)
                logger.error(
                    "Failed to load face recognition model",
                    model=target_model,
                    error=str(e),
                )
            finally:
                self._loading = False

    def _load_model(self, model_name: str) -> None:
        """Load an InsightFace model (runs in thread pool)."""
        os.environ["INSIGHTFACE_HOME"] = settings.insightface_models_path
        from insightface.app import FaceAnalysis  # type: ignore
        model = FaceAnalysis(
            name=model_name,
            allowed_modules=["detection", "recognition"],
        )
        model.prepare(ctx_id=-1, det_size=(640, 640))
        self._model = model

    def analyze_image(self, image_path: str) -> List[FaceResult]:
        """Detect faces in an image file. Synchronous — call via asyncio.to_thread."""
        if not self._ready or self._model is None:
            return []
        try:
            import numpy as np
            from PIL import Image, ImageOps
            img = ImageOps.exif_transpose(Image.open(image_path)).convert("RGB")
            img_array = np.array(img)
            faces = self._model.get(img_array)
            results = []
            for face in faces:
                x1, y1, x2, y2 = face.bbox.astype(int)
                bbox = (int(x1), int(y1), int(x2 - x1), int(y2 - y1))
                results.append(FaceResult(
                    bbox=bbox,
                    embedding=face.embedding,
                    det_score=float(face.det_score),
                ))
            return results
        except Exception as e:
            logger.error("Face analysis failed", image_path=image_path, error=str(e))
            return []

    def identify_faces(self, faces: List[FaceResult]) -> List[IdentifiedFace]:
        """Match detected faces against known persons using cosine similarity.
        Multiple embeddings per person: pick the best-scoring person.
        """
        import numpy as np

        threshold = settings.face_recognition_threshold
        cache = self._embeddings_cache

        items = []  # (person_id, name, normalized known embedding)
        normalized_cache = getattr(self, "_normalized_embeddings", None) or {}
        for emb_id, (person_id, person_name, known_emb) in cache.items():
            norm_known = (
                normalized_cache.get(emb_id)
                if len(normalized_cache) == len(cache)
                else None
            )
            if norm_known is None:
                norm_known = _normalize(known_emb)
            if norm_known is not None:
                items.append((person_id, person_name, norm_known))

        if not items:
            return [
                IdentifiedFace(
                    bbox=face.bbox,
                    name="Unknown",
                    score=0.0,
                    det_score=round(face.det_score, 3),
                )
                for face in faces
            ]

        matrix = np.stack([item[2] for item in items])

        identified = []
        for face in faces:
            norm_emb = _normalize(face.embedding)
            best_person_id, best_name, best_score = None, "Unknown", 0.0
            if norm_emb is not None:
                scores = matrix @ norm_emb
                best_per_person: Dict[int, Any] = {}
                for idx in np.nonzero(scores >= threshold)[0]:
                    person_id, person_name, _ = items[int(idx)]
                    score = float(scores[idx])
                    prev = best_per_person.get(person_id)
                    if prev is None or score > prev[1]:
                        best_per_person[person_id] = (person_name, score)
                if best_per_person:
                    best_person_id = max(
                        best_per_person, key=lambda pid: best_per_person[pid][1]
                    )
                    best_name, best_score = best_per_person[best_person_id]
            identified.append(IdentifiedFace(
                bbox=face.bbox,
                name=best_name,
                person_id=best_person_id,
                score=round(best_score, 3),
                det_score=round(face.det_score, 3),
            ))
        return identified

    def save_face_crop(
        self, image_path: str, bbox: tuple, event_id: int, face_idx: int
    ) -> str:
        """Crop an unrecognised face and save to face_crops directory.
        bbox is (x, y, w, h) — same format returned by analyze_image().
        """
        from PIL import Image, ImageOps
        img = ImageOps.exif_transpose(Image.open(image_path)).convert("RGB")
        x, y, w, h = bbox
        padding = int(max(w, h) * 0.6)
        x1 = max(0, x - padding)
        y1 = max(0, y - padding)
        x2 = min(img.width, x + w + padding)
        y2 = min(img.height, y + h + padding)
        crop = img.crop((x1, y1, x2, y2)).resize((200, 200))
        os.makedirs(settings.face_crops_path, exist_ok=True)
        path = os.path.join(settings.face_crops_path, f"{event_id}_{face_idx}.jpg")
        crop.save(path, "JPEG")
        return path

    def add_person(self, name: str, image_path: str) -> dict:
        """Detect face in image, store embedding + thumbnail. Returns person dict."""
        import numpy as np
        from PIL import Image, ImageOps

        os.makedirs(settings.persons_path, exist_ok=True)

        faces = self.analyze_image(image_path)
        if not faces:
            raise ValueError("No face detected in the uploaded image")
        usable_faces = [f for f in faces if is_usable_face(f)]
        if not usable_faces:
            raise ValueError(
                "Face is too small or unclear — please upload a closer, sharper photo"
            )

        best_face = pick_best_face(usable_faces)

        # Serialize embedding
        embedding_bytes = serialize_embedding(best_face.embedding)

        # Create person record (no embedding in known_persons)
        person_id = db.add_person(name)

        # Store embedding in DB first — if this fails, let the exception propagate
        emb_id = db.add_person_embedding(person_id, embedding_bytes, None)

        # Crop and save thumbnail (file I/O failures are non-fatal)
        thumb_path = None
        try:
            img = ImageOps.exif_transpose(Image.open(image_path)).convert("RGB")
            x, y, w, h = best_face.bbox
            padding = int(max(w, h) * 0.2)
            x1 = max(0, x - padding)
            y1 = max(0, y - padding)
            x2 = min(img.width, x + w + padding)
            y2 = min(img.height, y + h + padding)
            thumb = img.crop((x1, y1, x2, y2)).resize((200, 200))
            tmp_thumb = os.path.join(settings.persons_path, f"{person_id}_tmp.jpg")
            thumb.save(tmp_thumb, "JPEG")
            thumb_path = os.path.join(settings.persons_path, f"{person_id}_{emb_id}.jpg")
            os.rename(tmp_thumb, thumb_path)
            db.update_person_embedding_thumbnail(emb_id, thumb_path)
            db.update_person_thumbnail(person_id, thumb_path)
        except Exception as e:
            logger.warning("Failed to save person thumbnail", error=str(e))

        # Update cache
        self._refresh_embeddings_cache_sync()

        return {"id": person_id, "name": name, "thumbnail_path": thumb_path}

    def delete_person(self, person_id: int) -> bool:
        """Remove person from DB and cache, deleting all thumbnail files."""
        # Collect all thumbnail paths before deletion
        embeddings = db.get_person_embeddings(person_id)
        thumb_paths = [e["thumbnail_path"] for e in embeddings if e["thumbnail_path"]]
        deleted = db.delete_person(person_id)
        if deleted:
            self._embeddings_cache = {
                k: v for k, v in self._embeddings_cache.items()
                if v[0] != person_id
            }
            self._normalized_embeddings = {
                k: v for k, v in getattr(self, "_normalized_embeddings", {}).items()
                if k in self._embeddings_cache
            }
            for thumb in thumb_paths:
                try:
                    if os.path.exists(thumb):
                        os.remove(thumb)
                except Exception:
                    pass
        return deleted

    def refresh_embeddings_cache(self) -> None:
        """Reload all embeddings from DB into memory."""
        self._refresh_embeddings_cache_sync()

    def _refresh_embeddings_cache_sync(self) -> None:
        import numpy as np
        cache: Dict[int, Any] = {}
        normalized: Dict[int, Any] = {}
        for row in db.get_all_embeddings():
            try:
                emb = np.asarray(load_embedding(row["embedding"]), dtype=np.float32)
                norm = _normalize(emb)
                if norm is None:
                    logger.warning(
                        "Skipping invalid embedding",
                        embedding_id=row["id"],
                    )
                    continue
                cache[row["id"]] = (row["person_id"], row["name"], emb)
                normalized[row["id"]] = norm
            except Exception as e:
                logger.warning(
                    "Failed to load embedding",
                    embedding_id=row["id"],
                    error=str(e),
                )
        self._embeddings_cache = cache
        self._normalized_embeddings = normalized
        logger.info("Embeddings cache refreshed", count=len(cache))


# Module-level singleton
face_recognition_service = FaceRecognitionService()
