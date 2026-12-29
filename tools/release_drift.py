"""Compare private offline inventories. No discovery, repair or live job access."""
import argparse
import hashlib
import json
import re
from pathlib import Path, PurePosixPath


def require(condition):
    if not condition:
        raise ValueError("invalid inventory")


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def fields(value, keys):
    require(type(value) is dict and set(value) == set(keys.split()))


def digest(value, size=64):
    require(type(value) is str and re.fullmatch(r"[a-f0-9]+", value)
            and len(value) == size)


def identifier(value):
    require(type(value) is str and re.fullmatch(r"[a-zA-Z0-9_.-]+", value)
            and value not in (".", ".."))


def relative(value):
    require(type(value) is str and value and not value.startswith("/"))
    for segment in value.split("/"):
        identifier(segment)


def validate(record):
    fields(record, "version components")
    require(type(record["version"]) is int and record["version"] == 1)
    components = record["components"]
    require(type(components) is dict and components)
    for name, entry in components.items():
        identifier(name)
        fields(entry, "source files runtime jobs")
        source = entry["source"]
        if source is not None:
            if "legacy" in source:
                fields(source, "legacy")
                digest(source["legacy"])
            else:
                fields(source, "commit tree")
                digest(source["commit"], 40)
                digest(source["tree"], 40)
        if entry["runtime"] is not None:
            digest(entry["runtime"])
        files = entry["files"]
        if files is not None:
            require(type(files) is dict and files)
            for path, item in files.items():
                relative(path)
                require(all(str(p) not in files for p in PurePosixPath(path).parents))
                if "link" in item:
                    fields(item, "link")
                    relative(item["link"])
                    # Exact root-relative target of a verified internal regular file.
                    require(item["link"] in files and "link" not in files[item["link"]])
                else:
                    fields(item, "sha256 mode")
                    digest(item["sha256"])
                    require(re.fullmatch(r"[0-7]{4}", item["mode"]))
        jobs = entry["jobs"]
        if jobs is not None:
            require(type(jobs) is dict)
            for label, job in jobs.items():
                identifier(label)
                fields(job, "disk loaded")
                for value in job.values():
                    if value is not None:
                        digest(value)
    return components


def compare(expected, observed, main=None):
    """Return sorted opaque field locations. Never include supplied text."""
    approved, actual = validate(expected), validate(observed)
    findings = []
    if main is not None:
        digest(main, 40)
    for i, name in enumerate(sorted(approved.keys() | actual.keys())):
        prefix = f"component[{i}]"
        if name not in approved or name not in actual:
            findings.append(prefix + (".missing" if name in approved else ".extra"))
            continue
        left, right = approved[name], actual[name]
        for key in ("source", "runtime", "files", "jobs"):
            a, b = left[key], right[key]
            point = prefix + "." + key
            if a is None or b is None:
                findings.append(point + ".unknown")
            elif key in ("source", "runtime"):
                if a != b:
                    findings.append(point + ".changed")
                elif key == "source" and main and a.get("commit", main) != main:
                    findings.append(point + ".approved-pin")
            else:
                for j, item in enumerate(sorted(a.keys() | b.keys())):
                    slot = f"{point}[{j}]"
                    if item not in a or item not in b:
                        findings.append(slot + (".missing" if item in a else ".extra"))
                        continue
                    old, new = a[item], b[item]
                    for field in sorted(old.keys() | new.keys()):
                        if field not in old or field not in new:
                            findings.append(slot + ".type")
                            break
                        if old[field] is None or new[field] is None:
                            findings.append(slot + "." + field + ".unknown")
                        elif old[field] != new[field]:
                            findings.append(slot + "." + field + ".changed")
                    if key == "jobs":
                        for side, job in (("baseline", old), ("observed", new)):
                            if None not in job.values() and job["disk"] != job["loaded"]:
                                findings.append(slot + "." + side + ".loaded-mismatch")
    return findings


def read_record(path):
    path = Path(path)
    require(not path.is_symlink() and path.is_file())
    with path.open("rb") as stream:
        data = stream.read(4_194_305)
    require(len(data) <= 4_194_304)
    return json.loads(data, object_pairs_hook=unique), hashlib.sha256(data).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("approved")
    parser.add_argument("observed")
    parser.add_argument("--main")
    args = parser.parse_args(argv)
    try:
        expected, first = read_record(args.approved)
        observed, second = read_record(args.observed)
        findings = compare(expected, observed, args.main)
    except (OSError, ValueError, TypeError, RecursionError):
        print('{"status":"invalid"}')
        return 2
    blocked = any(not f.endswith(".approved-pin") for f in findings)
    print(json.dumps(dict(version=1, approved_sha256=first, observed_sha256=second,
                          main=args.main, findings=findings,
                          status="review" if blocked else "match"), sort_keys=True))
    return int(blocked)


if __name__ == "__main__":
    raise SystemExit(main())
