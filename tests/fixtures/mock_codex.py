#!/usr/bin/env python3
"""Offline Terra stand-in. Its containing directory selects the failure mode."""

import json
import pathlib
import sys

arguments = sys.argv[1:]
output = pathlib.Path(arguments[arguments.index("-o") + 1])
output.parent.mkdir(parents=True, exist_ok=True)
with (output.parent / "invocations.txt").open("a") as stream:
    stream.write("call\n")
sys.stderr.write("mock codex stderr\n")
if "flaky" in pathlib.Path(__file__).parent.name and output.name == "response.1.json":
    sys.exit(7)
if "fail" in pathlib.Path(__file__).parent.name:
    sys.exit(7)
if "invalid" in pathlib.Path(__file__).parent.name:
    output.write_text("invalid JSON")
elif "slow" in pathlib.Path(__file__).parent.name:
    import time

    time.sleep(5)
else:
    output.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "seg_id": "s0001.01",
                        "terms": [{"label": "jurisdiction", "quote": "compétence obligatoire"}],
                    }
                ]
            }
        )
    )
