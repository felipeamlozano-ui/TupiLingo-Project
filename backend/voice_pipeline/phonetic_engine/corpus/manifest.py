"""Corpus manifest management and canonical Navarro 22-word registry."""

from __future__ import annotations

import json
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class NavarroWordSpec:
    word_id: str
    word: str
    ipa: str
    timestamp: str
    priority_review: bool = False


NAVARRO_22_WORDS: List[NavarroWordSpec] = [
    NavarroWordSpec("01", unicodedata.normalize("NFC", "'y"), unicodedata.normalize("NFC", "/ʔɨ/"), "13.39.04"),
    NavarroWordSpec("02", unicodedata.normalize("NFC", "sy"), unicodedata.normalize("NFC", "/sɨ/"), "13.39.30"),
    NavarroWordSpec("03", unicodedata.normalize("NFC", "yby"), unicodedata.normalize("NFC", "/ɨˈβɨ/"), "13.39.48"),
    NavarroWordSpec("04", unicodedata.normalize("NFC", "pirá"), unicodedata.normalize("NFC", "/piˈɾa/"), "13.40.15"),
    NavarroWordSpec("05", unicodedata.normalize("NFC", "pyra"), unicodedata.normalize("NFC", "/ˈpɨ.ɾa/"), "13.40.37"),
    NavarroWordSpec("06", unicodedata.normalize("NFC", "e'yma"), unicodedata.normalize("NFC", "/eˈʔɨ̃.ma/"), "13.41.14", priority_review=True),
    NavarroWordSpec("07", unicodedata.normalize("NFC", "tatá"), unicodedata.normalize("NFC", "/taˈta/"), "13.41.29"),
    NavarroWordSpec("08", unicodedata.normalize("NFC", "tatã"), unicodedata.normalize("NFC", "/taˈtã/"), "13.43.04", priority_review=True),
    NavarroWordSpec("09", unicodedata.normalize("NFC", "kunhã"), unicodedata.normalize("NFC", "/kuˈɲã/"), "13.43.17"),
    NavarroWordSpec("10", unicodedata.normalize("NFC", "mokõî"), unicodedata.normalize("NFC", "/moˈkõj/"), "13.43.33"),
    NavarroWordSpec("11", unicodedata.normalize("NFC", "nhũ"), unicodedata.normalize("NFC", "/ɲũ/"), "13.43.47"),
    NavarroWordSpec("12", unicodedata.normalize("NFC", "ka'a"), unicodedata.normalize("NFC", "/kaˈʔa/"), "13.44.03"),
    NavarroWordSpec("13", unicodedata.normalize("NFC", "mba'e"), unicodedata.normalize("NFC", "/mbaˈʔe/"), "13.44.13"),
    NavarroWordSpec("14", unicodedata.normalize("NFC", "nhe'enga"), unicodedata.normalize("NFC", "/ɲeˈʔẽ.ŋa/"), "13.44.29"),
    NavarroWordSpec("15", unicodedata.normalize("NFC", "abá"), unicodedata.normalize("NFC", "/aˈβa/"), "13.44.52"),
    NavarroWordSpec("16", unicodedata.normalize("NFC", "taba"), unicodedata.normalize("NFC", "/ˈta.βa/"), "13.45.14"),
    NavarroWordSpec("17", unicodedata.normalize("NFC", "mboîa"), unicodedata.normalize("NFC", "/mboˈja/"), "13.45.28"),
    NavarroWordSpec("18", unicodedata.normalize("NFC", "îakaré"), unicodedata.normalize("NFC", "/ja.kaˈɾe/"), "13.45.43"),
    NavarroWordSpec("19", unicodedata.normalize("NFC", "îagûara"), unicodedata.normalize("NFC", "/jaˈɣʷa.ɾa/"), "13.45.58"),
    NavarroWordSpec("20", unicodedata.normalize("NFC", "kuarasy"), unicodedata.normalize("NFC", "/kʷa.ɾaˈsɨ/"), "13.46.15"),
    NavarroWordSpec("21", unicodedata.normalize("NFC", "apŷaba"), unicodedata.normalize("NFC", "/aˈpɨ̯a.βa/"), "13.46.31"),
    NavarroWordSpec("22", unicodedata.normalize("NFC", "paranã"), unicodedata.normalize("NFC", "/pa.ɾaˈnã/"), "13.46.52"),
]

NAVARRO_BY_TIMESTAMP: Dict[str, NavarroWordSpec] = {w.timestamp: w for w in NAVARRO_22_WORDS}
NAVARRO_BY_WORD_ID: Dict[str, NavarroWordSpec] = {w.word_id: w for w in NAVARRO_22_WORDS}


@dataclass
class CorpusEntry:
    recording_id: str
    word_id: str
    word: str
    ipa: str
    timestamp: str
    original_filename: str
    original_path: str
    sha256: str
    codec: str
    sample_rate: int
    channels: int
    duration: float
    ingestion_date: str
    processing_status: str
    review_status: str
    priority_review: bool = False
    processed_48k_path: Optional[str] = None
    processed_22k_path: Optional[str] = None
    integrity_48k: Dict[str, Any] = field(default_factory=dict)
    integrity_22k: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CorpusEntry":
        return cls(**data)


@dataclass
class CorpusManifest:
    corpus_name: str = "navarro_22"
    speaker: str = "Prof. Eduardo de Almeida Navarro"
    historical_stage: str = "Tupi Antigo clássico"
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    entries: List[CorpusEntry] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "corpus_name": self.corpus_name,
            "speaker": self.speaker,
            "historical_stage": self.historical_stage,
            "updated_at": self.updated_at,
            "total_recordings": len(self.entries),
            "entries": [e.to_dict() for e in sorted(self.entries, key=lambda x: x.word_id)],
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CorpusManifest":
        return cls(
            corpus_name=data.get("corpus_name", "navarro_22"),
            speaker=data.get("speaker", "Prof. Eduardo de Almeida Navarro"),
            historical_stage=data.get("historical_stage", "Tupi Antigo clássico"),
            updated_at=data.get("updated_at", datetime.now(timezone.utc).isoformat()),
            entries=[CorpusEntry.from_dict(e) for e in data.get("entries", [])],
        )

    def get_by_recording_id(self, recording_id: str) -> Optional[CorpusEntry]:
        for e in self.entries:
            if e.recording_id == recording_id:
                return e
        return None

    def upsert_entry(self, entry: CorpusEntry) -> None:
        for idx, existing in enumerate(self.entries):
            if existing.recording_id == entry.recording_id:
                self.entries[idx] = entry
                return
        self.entries.append(entry)


def load_manifest(manifest_path: Path) -> CorpusManifest:
    if not manifest_path.exists():
        return CorpusManifest()
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    return CorpusManifest.from_dict(data)


def save_manifest(manifest: CorpusManifest, manifest_path: Path) -> Path:
    manifest.updated_at = datetime.now(timezone.utc).isoformat()
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return manifest_path
