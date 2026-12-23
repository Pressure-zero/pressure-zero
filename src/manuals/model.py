"""Shared parse model for every source format."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Para:
    text: str
    pdf_page: int          # 1-based
    page_ref: str | None   # the manual's own page reference, e.g. "3-3", "DSC-28-10-20 P 2/4"
    date: str | None
    rev: str | None
    subhead: bool = False
    applic: str | None = None   # block-level applicability (Airbus "Applicable to:"), if any
    ident: str | None = None    # Airbus documentary-unit ident, if any
    du: int | None = None       # documentary-unit index within the section


@dataclass
class Section:
    number: str
    title: str
    level: int
    paras: list[Para] = field(default_factory=list)
    figures: list[tuple[int, tuple[float, float, float, float]]] = field(default_factory=list)
    applicability: str | None = None
    ata: str | None = None          # ATA chapter, e.g. "28"
    kind: str = "content"           # content | admin (admin = indexed as text but not searchable)
    dus: list[tuple[str | None, str | None]] = field(default_factory=list)  # (applic, ident) per DU


@dataclass
class Parsed:
    title: str
    rev: str | None
    date: str | None
    pages: list
    sections: list[Section]
    cover_rev: str | None = None
    cover_date: str | None = None
    warnings: list[str] = field(default_factory=list)
    default_applic: str | None = None   # manual-wide applicability (e.g. a per-aircraft QRH)
