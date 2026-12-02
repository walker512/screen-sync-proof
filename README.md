# Screen Sync Proof

Offline check for cue marker evidence from a synchronized playback run. It
answers: **did every expected screen report every cue exactly once, and did
the marker timings stay within the chosen budget throughout the run?**
It checks supplied data, not an onsite light or rendering system.

```sh
python proof.py example.json
python -m unittest -v
```

Python 3.9+; standard library only. Local files, no device access, controller,
account, or secret. The example is fictional: the east wall starts 100 µs
late and ends 200 µs late. Its peak change is 100 µs; the supplied 500 µs skew
and 150 µs drift budgets both pass. Exit 0 = passed, 1 = failed, 2 = invalid
input, and 3 = inconclusive. The CLI emits JSON.

## Input

Copy the fields in `example.json`. The ordered `cues` list and the
`screens` map are the expectation, independent of the captured `markers`.
The `reference` names one of those screens. Markers can come in any file order,
but each screen's matched timestamps must strictly increase in cue order.
All times and tolerances are integer microseconds on a run-relative timebase,
bounded to 10^15; offset can be signed. Float, string and boolean times are
rejected. Input is limited to 2 MiB, 16 screens, 512 cues and 32,768 markers.

- **Same clock:** explicitly give screens the same `domain` name, a zero
  `offset_us`, no anchors, and a conservative `uncertainty_us` for each
  marker. The reference has that same shape. The name asserts an independently
  justified common timebase; this tool cannot inspect its origin.
- **Different clock:** transform each local marker to reference time with
  `reference_estimate = at_us + offset_us`. Supply exactly two bracketing
  `anchors` for the non-reference screen, each an object containing
  `local_us`, `reference_us`, and `uncertainty_us`. Both axes must increase,
  all that screen's markers must be in range, and each declared anchor must
  fit: `abs(local_us + offset_us - reference_us) + anchor_uncertainty <= screen_uncertainty`.
  Record the screen bound conservatively: it covers projection error and
  timestamp error over the **entire** bracket, not just two samples. Anchors
  only check internal consistency; they cannot independently prove that bound,
  account for unmodelled clock-rate changes, or authenticate the recorder.
- **Unknown clock or bound:** use `null` for the uncertain field, never guess
  zero. Missing, inconsistent or out-of-range calibration is inconclusive
  unless another finding conclusively fails the capture.

## How verdicts work

Each cue reports all pairwise signed skews, including pairs that do not contain
the reference. Each non-reference screen also reports its signed-skew change
from the first cue at **every** later cue. This catches a transient mid-run
outlier that disappears by the last cue. The report includes the peak lower
and upper drift bounds and names the cue at the peak upper bound.

For an estimate `d` and total uncertainty `u`, the absolute band is
`[max(0, abs(d)-u), abs(d)+u]`. Add the uncertainty of both observations for
skew and of both skew estimates for drift. Only a full band at or within the
limit passes. A band crossing the limit is inconclusive, not rounded down.
Missing or duplicate markers and non-increasing timestamps fail capture
integrity. Passing does not imply any frame was rendered on a physical display.
Marker scope, clock provenance and meaningful tolerance selection remain the
operator's responsibility. The output exposes only supplied screen/cue IDs and
derived measurements, not raw media.

The tests reproduce a 600 µs mid-run drift spike followed by a return to zero
relative drift: an end-only check misses it. They also cover the case where
two screens sit on opposite sides of a reference and only the pairwise skew
crosses the limit.

MIT · walker512.
