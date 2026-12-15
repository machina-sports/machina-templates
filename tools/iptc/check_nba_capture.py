"""Regenerate a Sports Skills observation with the authoritative serializer."""
import json
import sys
from pathlib import Path

from .canonical.ids import surrogate_resolver
from .canonical.rights import rights_findings
from .canonical.serialize import canonical_envelope


def check(folder):
    observation = json.loads((folder / "observation.json").read_text())
    doc = json.loads((folder / "envelope.json").read_text())
    expected = canonical_envelope(observation, id_resolver=surrogate_resolver("sports-skills/espn"))
    if doc != expected:
        raise ValueError("Canonical serialization differs from Templates")
    if rights_findings(doc, "prototype") or [
        f["code"] for f in rights_findings(doc, "production")
    ] != ["rights-prototype-only"]:
        raise ValueError("Expected prototype-only data")


if __name__ == "__main__":
    check(Path(sys.argv[1]))
