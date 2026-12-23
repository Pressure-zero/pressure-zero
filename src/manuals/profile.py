"""The profile: everything that belongs to ONE user's library rather than to the app.

The core (this package) never names an operator, a fleet, a registration or a person. Those live in a profile:
the generic one below (what the shared app uses), or a private one in its own package `manuals_<name>` that the
shared build never contains.

Which profile is used is written in the library's `library.json` as `"_profile": "<name>"` — explicit, so a library
that needs its profile can never silently fall back to generic (that would turn off aircraft filtering). The
environment variable MANUALS_PROFILE overrides it (tests use MANUALS_PROFILE=generic).
"""
from __future__ import annotations

import importlib
import re

from . import config

NEVER = re.compile(r"(?!)")   # matches nothing


class Profile:
    name = "generic"

    # ---- the app page (placeholders in static/index.html) ----
    page_title = "Pressure Zero"
    brand = "Pressure Zero"
    brand_sub = "study aid · not an operational document"

    # ---- the library ----
    # Can documents be added / replaced / removed in the app? (False where another machine is the master copy.)
    library_editable = True
    library_note = ""            # shown on the Documents tab

    # ---- Ask ----
    # Opening lines of the system prompt (who is asking, what is in the library). The rules that follow are core.
    ask_intro = ("You answer questions from a pilot about the documents in their own library, for personal study.\n"
                 "Which documents are in the library: the tools accept their ids; search all of them when unsure.\n")
    ask_examples: list[str] = []     # example questions on the empty Ask page
    # Manual ids offered to the model. None = the manuals currently indexed.
    fixed_manual_ids: list[str] | None = None

    # ---- registrations / applicability ----
    reg_tail_re = NEVER          # search: group(1) = a registration WITHOUT its prefix, as printed in "Applicable to:"
    reg_full_re = NEVER          # fleet descriptions: a full registration
    reg_prefix = ""              # nationality prefix that reg_tail_re leaves out
    mixed_applic_re = NEVER      # a registration list that also names a TYPE → cannot exclude safely, keep the block
    # Web Manuals titles that state their own applicability: "(… only)"
    title_applic_re = re.compile(r"\(([^()]*\bonly\b[^()]*)\)", re.I)

    # ---- fleet ----
    fleet_confirmed_cli = "(confirmed)"
    fleet_confirmed_mcp = " [confirmed]"
    fleet_unconfirmed_mcp = " [from manuals, not yet confirmed]"

    def variant_of(self, model: str) -> str | None:
        return None

    # ---- ingest ----
    def detect_format(self, doc) -> str | None:
        """A profile-specific source format for this open PDF, or None (the core then detects its own formats)."""
        return None

    def parser(self, fmt: str):
        """Parser for a profile-specific format: f(pdf_path, manual) -> Parsed, or None."""
        return None

    def after_parse(self, con, fmt: str, pdf, manual: str, parsed) -> None:
        """Called right after a PDF is parsed, before it is stored (e.g. read a fleet table from it)."""

    def after_revision_live(self) -> None:
        """Called when a new revision has gone live."""

    # ---- command line ----
    def add_commands(self, sub, after: str) -> None:
        """Add profile-only subcommands; called after the core command named `after` is registered."""

    # ---- speech (a hint for Whisper, not a filter) ----
    stt_vocab = ("ECAM, EICAS, FMS, FMGS, FADEC, APU, PFD, ND, MCDU, MEL, QRH, FCOM, FCTM, "
                 "MTOW, MLW, MZFW, ZFW, CG, trim tank, centre tank, inner tank, outer tank, crossfeed, jettison, "
                 "fuel imbalance, weather radar, windshear, TCAS, EGPWS, "
                 "flight time limitations, FDP, rest period, dispatch, deferred defect, CAT II, CAT III, ILS, RNP, "
                 "tailwind, crosswind, V1, VR, V2, flaps, slats, spoilers, thrust reverser, autobrake, hydraulic.")

    # ---- MCP server ----
    mcp_intro = "Search the indexed manuals (local index). "
    mcp_search_doc = """Hybrid keyword + meaning search across the indexed manuals (current revisions only by default).
    manual: optional filter — one manual id as listed by manuals_list.
    aircraft: optional registration — drops blocks marked for OTHER aircraft only. include_archived: also search
    superseded revisions (hits are marked [ARCHIVED revision] — never present those as current). Returns passages
    with full citations and applicability."""


def _load() -> Profile:
    name = config.PROFILE_NAME             # MANUALS_PROFILE, else library.json "_profile", else generic
    if name == "generic":
        return Profile()
    module = f"manuals_{name}"
    try:
        mod = importlib.import_module(module)
    except ModuleNotFoundError as e:
        if e.name != module:
            raise
        raise RuntimeError(f"This library uses profile {name!r}, but its module {module!r} is not installed.") from None
    return mod.PROFILE


P = _load()
