"""Season-specific identity table. Program IDs are permanent and never renumbered."""
import csv
import hashlib
import io

import re




def load_registry(raw):
    teams, program_ids, locations, market_names = {}, set(), set(), set()
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8"))):
        key, uid = row["espn_id"], row["program_id"]
        location = row["location"].casefold()
        if (not key.isdigit() or key in teams or not re.fullmatch(r"MBB-[0-9]{4}", uid)
                or uid in program_ids or not location or location in locations
                or not row["display_name"] or row["division"] not in {"D1", "outside_D1"}
                or bool(row["conference"]) != (row["division"] == "D1")):
            raise ValueError(f"invalid or duplicate school {key}")
        label, suffix, example = row["kalshi_label"], row["kalshi_suffix"], row["example_ticker"]
        if any((label, suffix, example)):
            # Only the approved Michigan-Dearborn identity may use this compound suffix.
            exact_mid = (key == "2391" and uid == "MBB-0433"
                         and row["location"] == "Michigan Dearborn"
                         and label == "Michigan-Dearborn" and suffix == "MI-D"
                         and example == "KXNCAAMBGAME-26DEC29MI-DCMU-MI-D")
            if (not label or not (exact_mid or re.fullmatch("[A-Z0-9]+", suffix))
                    or not example.startswith("KXNCAAMBGAME-")
                    or not example.endswith("-" + suffix) or label.casefold() in market_names):
                raise ValueError(f"invalid or ambiguous market identity {key}")
            market_names.add(label.casefold())
        teams[key] = row
        program_ids.add(uid)
        locations.add(location)
    if sum(row["division"] == "D1" for row in teams.values()) != 365:
        raise ValueError("unexpected 2026-27 Division I roster size")
    return teams


class Registry:
    """One explicitly supplied registry version per replay or collection."""
    def __init__(self, raw):
        self.raw = raw
        self.digest = hashlib.sha256(raw).hexdigest()
        self.teams = load_registry(raw)
        self.aliases = {key: (row["location"], row["kalshi_label"], row["kalshi_suffix"])
                        for key, row in self.teams.items() if row["kalshi_label"]}

    def identify(self, team):
        row = self.teams.get(team["id"])
        if not row:
            return "unknown"
        if row["location"] != team["location"] or row["display_name"] != team["name"]:
            return "conflict"
        return row["division"]
