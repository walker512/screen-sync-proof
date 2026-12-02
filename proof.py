"""Check offline, timestamped playback marker evidence for synchronized screens."""
import argparse
from collections import defaultdict
from itertools import combinations
import json
import re
import sys

LIMIT = 2_097_152
CAP = 1_000_000_000_000_000
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", re.ASCII)


class Invalid(ValueError):
    """Malformed or unsupported evidence document."""


def schema(item, required, optional=""):
    required, optional = set(required.split()), set(optional.split())
    if not isinstance(item, dict) or not required <= item.keys() <= required | optional:
        raise Invalid("unexpected or missing object fields")


def token(raw):
    if not isinstance(raw, str) or not ID.fullmatch(raw):
        raise Invalid("invalid cue, clock-domain or screen identifier")
    return raw


def integer(raw, *, signed=False):
    if type(raw) is not int or not (-CAP if signed else 0) <= raw <= CAP:
        raise Invalid("expect bounded integer microseconds, not float or boolean")
    return raw


def maybe(raw, parse):
    return None if raw is None else parse(raw)


def load(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise Invalid("duplicate JSON key")
            result[key] = value
        return result

    def reject(_):
        raise Invalid("non-finite JSON number")

    with open(path, "rb") as handle:
        data = handle.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise Invalid("input exceeds 2 MiB")
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject)


def parse(data):
    schema(data, "schema reference screens cues markers max_skew_us max_drift_us")
    if type(data["schema"]) is not int or data["schema"] != 1:
        raise Invalid("expected schema integer 1")
    reference = token(data["reference"])
    screens, cues, markers = data["screens"], data["cues"], data["markers"]
    max_skew, max_drift = map(integer, (data["max_skew_us"], data["max_drift_us"]))
    if not isinstance(screens, dict) or not 2 <= len(screens) <= 16 or reference not in screens:
        raise Invalid("expected 2 to 16 screens, including the reference")
    clock = {}
    for name, item in screens.items():
        token(name)
        schema(item, "domain offset_us uncertainty_us", "anchors")
        domain = maybe(item["domain"], token)
        offset = maybe(item["offset_us"], lambda raw: integer(raw, signed=True))
        uncertainty = maybe(item["uncertainty_us"], integer)
        anchors = item.get("anchors", [])
        if not isinstance(anchors, list) or len(anchors) not in (0, 2):
            raise Invalid("supply exactly two calibration anchors or none")
        points = []
        for point in anchors:
            schema(point, "local_us reference_us uncertainty_us")
            points.append(tuple(integer(point[key]) for key in ("local_us", "reference_us", "uncertainty_us")))
        clock[name] = (domain, offset, uncertainty, points)
    if not isinstance(cues, list) or not 2 <= len(cues) <= 512:
        raise Invalid("expected 2 to 512 ordered cues")
    cues = [token(cue) for cue in cues]
    known = set(cues)
    if len(known) != len(cues):
        raise Invalid("duplicate cue in cue order")
    if not isinstance(markers, list) or len(markers) > 32768:
        raise Invalid("expected at most 32768 markers")
    hits = defaultdict(list)
    for row in markers:
        schema(row, "cue screen at_us")
        cue, screen = token(row["cue"]), token(row["screen"])
        if cue not in known or screen not in clock:
            raise Invalid("unknown screen or cue on a marker")
        hits[cue, screen].append(integer(row["at_us"]))
    return reference, clock, cues, hits, max_skew, max_drift


def alignments(reference, clocks, cues, hits, issues):
    """Return allowed (offset, uncertainty, method) for each clock or None."""
    ref_domain, ref_offset, ref_error, ref_anchors = clocks[reference]
    verified = ref_domain is not None and ref_offset == 0 and ref_error is not None and not ref_anchors
    result = {}
    for name, (domain, offset, error, anchors) in sorted(clocks.items()):
        reason = None
        if not verified:
            reason = "reference_clock_not_declared"
        elif domain is None or offset is None or error is None:
            reason = "unknown_clock"
        elif domain == ref_domain:
            if offset != 0 or anchors:
                reason = "inconsistent_shared_domain"
            else:
                result[name] = (0, error, "declared_shared_domain")
        elif len(anchors) != 2:
            reason = "missing_clock_anchors"
        else:
            (a, ar, au), (b, br, bu) = anchors
            samples = [x for cue in cues for x in hits.get((cue, name), ())]
            if not a < b or not ar < br:
                reason = "nonincreasing_clock_anchors"
            elif samples and not (a <= min(samples) and max(samples) <= b):
                reason = "markers_outside_clock_anchors"
            elif any(abs((local + offset) - ref) + uncertainty > error
                     for local, ref, uncertainty in anchors):
                reason = "anchors_exceed_declared_uncertainty"
            else:
                result[name] = (offset, error, "two_anchor_offset")
        if reason:
            issues.append({"level": "unknown", "code": reason, "screen": name})
            result[name] = None
    return result


def band(delta, uncertainty, limit):
    low = max(0, abs(delta) - uncertainty)
    high = abs(delta) + uncertainty
    status = "failed" if low > limit else "unknown" if high > limit else "passed"
    return {"status": status, "signed_us": delta, "uncertainty_us": uncertainty,
            "min_abs_us": low, "max_abs_us": high, "limit_us": limit}


def evaluate(document):
    reference, clocks, cues, hits, max_skew, max_drift = parse(document)
    issues = []
    results = []
    previous = {}
    initial_skew = {}
    drift_values = defaultdict(list)
    screen_names = sorted(clocks)
    align = alignments(reference, clocks, cues, hits, issues)
    for cue in cues:
        observations = {}
        for name in screen_names:
            sample = hits.get((cue, name), ())
            if len(sample) != 1:
                issues.append({"level": "failed", "code": "missing_marker" if not sample else
                               "duplicate_marker", "cue": cue, "screen": name, "count": len(sample)})
                continue
            local = sample[0]
            if name in previous and local <= previous[name]:
                issues.append({"level": "failed", "code": "nonincreasing_cue_marker", "cue": cue, "screen": name})
            previous[name] = local
            if align[name] is not None:
                offset, uncertainty, _method = align[name]
                observations[name] = (local + offset, uncertainty)
        row = {"cue": cue, "comparisons": []}
        if reference in observations:
            ref, ref_error = observations[reference]
            for name in screen_names:
                if name == reference or name not in observations:
                    continue
                instant, error = observations[name]
                skew = instant - ref
                uncertainty = error + ref_error
                evidence = {"screen": name, "skew": band(skew, uncertainty, max_skew)}
                if evidence["skew"]["status"] != "passed":
                    issues.append({"level": evidence["skew"]["status"], "code": "skew_threshold",
                                   "cue": cue, "screen": name})
                if cue == cues[0]:
                    initial_skew[name] = (skew, uncertainty)
                elif name in initial_skew:
                    origin, origin_uncertainty = initial_skew[name]
                    drift = band(skew - origin, uncertainty + origin_uncertainty, max_drift)
                    evidence["drift_from_first"] = drift
                    drift_values[name].append((cue, drift))
                    if drift["status"] != "passed":
                        issues.append({"level": drift["status"], "code": "drift_threshold",
                                       "cue": cue, "screen": name})
                row["comparisons"].append(evidence)
        row["additional_pairs"] = []
        for left, right in combinations((key for key in observations if key != reference), 2):
            a, a_error = observations[left]
            b, b_error = observations[right]
            measures = band(b - a, a_error + b_error, max_skew)
            row["additional_pairs"].append({"screens": [left, right], "skew": measures})
            if measures["status"] != "passed":
                issues.append({"level": measures["status"], "code": "pairwise_skew_threshold",
                               "cue": cue, "screens": [left, right]})
        results.append(row)
    summary = {}
    for name, points in sorted(drift_values.items()):
        cue, peak = max(points, key=lambda point: point[1]["max_abs_us"])
        summary[name] = {"peak_upper_bound_cue": cue, "peak_upper_bound_us": peak["max_abs_us"],
                         "peak_lower_bound_us": max(d["min_abs_us"] for _, d in points)}
    status = ("failed" if any(x["level"] == "failed" for x in issues) else
              "inconclusive" if issues else "passed")
    return {"status": status, "reference": reference, "issues": issues, "cues": results,
            "drift_summary": summary,
            "clock_evidence": {name: alignment[2] if alignment else None
                               for name, alignment in sorted(align.items())}}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("file")
    args = cli.parse_args(argv)
    try:
        output = evaluate(load(args.file))
    except (OSError, ValueError, RecursionError) as exc:
        output = {"status": "invalid", "reason": str(exc) if isinstance(exc, Invalid)
                  else "unreadable or invalid UTF-8 JSON"}
    print(json.dumps(output, ensure_ascii=True, indent=2))
    return {"passed": 0, "failed": 1, "invalid": 2, "inconclusive": 3}[output["status"]]


if __name__ == "__main__":
    sys.exit(main())
