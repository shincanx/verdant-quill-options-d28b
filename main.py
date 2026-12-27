"""Verdant Quill Options Desk -- sandbox entrypoint for predicted-options-all-week-01.

What this file is
-----------------
The make.fun grading sandbox runs this module offline, with no network and no
secrets, exactly once. Its single job is to hand the grader the bind receipt
that ties this repository to the live predicted.gg agent that trades the race:
``PREDICTED.json``, committed at the repository root next to this file. The
receipt inside it was produced before submission by placing one far-below-touch
resting limit order on predicted.gg carrying the deterministic bind nonce, so
the signed order and receipt together prove which fresh agent belongs to this
entry without ever exposing that agent's API key.

Design choices, and why they are boring on purpose
--------------------------------------------------
* Byte-identical copy. The file is read as raw bytes from the directory that
  contains this module (located through ``__file__``, never through the
  current working directory, which the sandbox does not promise) and written
  out unchanged. No JSON round-trip, no re-serialisation, no newline
  translation: the grader compares the receipt against predicted.gg's signed
  witness log, so even a harmless-looking reformat would be a needless risk.
* One destination, taken from the environment. The only place this program
  writes is the directory named by the ``MAKEFUN_OUTPUT_DIR`` environment
  variable, which the harness sets for every entry. There is deliberately no
  fallback path baked into the code: if the variable is missing, the program
  says so and exits non-zero instead of guessing somewhere to write. A wrong
  guess would either lose the receipt or scribble outside the sandbox's
  designated area, and both are worse than a loud failure.
* Standard library only, no imports beyond ``os``, ``sys`` and ``pathlib``.
  The sandbox is Python 3.13 with nothing installed for us, and this task
  needs nothing more.
* Fail loudly, succeed quietly. A missing receipt or an unwritable
  destination prints one clear line to stderr and returns exit code 1, so a
  broken entry is visible in the grading log rather than silently scoring
  zero. Success prints nothing at all.

Where the actual trading lives
------------------------------
Not here. The live strategy is ``bot.py`` in this same repository; it runs on
the entrant's own machine against the predicted.gg paper markets during the
race week (Deribit crypto options around the clock, US listed options in the
regular NYSE session), buying small, defined-risk long option positions --
long at-the-money straddles in tiny premium slices -- because the race is
scored by MPPM with gamma = 10, which punishes variance and drawdown far more
than it rewards a lucky directional punt. This sandbox module never trades,
never touches the network, and never sees a credential; it only carries the
receipt from the repository to the grader, unchanged.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

RECEIPT_NAME = "PREDICTED.json"
OUTPUT_ENV_VAR = "MAKEFUN_OUTPUT_DIR"


def receipt_source() -> Path:
    """The committed bind receipt, beside this module wherever it is checked out."""
    return Path(__file__).resolve().parent / RECEIPT_NAME


def main() -> int:
    output_dir_raw = os.environ.get(OUTPUT_ENV_VAR, "").strip()
    if not output_dir_raw:
        print(f"{OUTPUT_ENV_VAR} is not set; nowhere sanctioned to write {RECEIPT_NAME}",
              file=sys.stderr)
        return 1
    source = receipt_source()
    try:
        payload = source.read_bytes()
    except OSError as exc:
        print(f"could not read {RECEIPT_NAME} beside main.py: {exc}", file=sys.stderr)
        return 1
    if not payload.strip():
        print(f"{RECEIPT_NAME} beside main.py is empty; refusing to hand over a blank receipt",
              file=sys.stderr)
        return 1
    if not payload.lstrip().startswith(b"{"):
        # The bind receipt is a JSON object; anything else means the committed
        # file is not the receipt this entry was bound with.
        print(f"{RECEIPT_NAME} beside main.py is not a JSON object; refusing to hand it over",
              file=sys.stderr)
        return 1
    try:
        os.makedirs(os.environ["MAKEFUN_OUTPUT_DIR"], exist_ok=True)
        with open(os.path.join(os.environ["MAKEFUN_OUTPUT_DIR"], RECEIPT_NAME), "wb") as fh:
            fh.write(payload)
    except OSError as exc:
        print(f"could not write {RECEIPT_NAME} into {OUTPUT_ENV_VAR}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
