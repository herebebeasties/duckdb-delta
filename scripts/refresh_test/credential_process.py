#!/usr/bin/env python3
"""Deterministic AWS credential_process helper for offline S3 refresh tests.

Mints sequential temporary credentials (AKIAKEY1/TOKEN_1, AKIAKEY2/TOKEN_2, ...)
backed by a state file in DELTA_REFRESH_STATE_DIR. Invocation 3 returns an
expiration 30s in the future (within delta's 60s proactive refresh margin) so
tests can verify proactive refresh sends zero requests with TOKEN_3.
"""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

state_dir = Path(sys.argv[1])
state_file = state_dir / "cred_state.json"

if state_file.exists():
    state = json.loads(state_file.read_text())
else:
    state = {"calls": 0}

state["calls"] += 1
idx = state["calls"]
state_file.write_text(json.dumps(state))

now = datetime.now(UTC)
ttl = timedelta(seconds=30) if idx == 4 else timedelta(hours=2)
expiration = (now + ttl).strftime("%Y-%m-%dT%H:%M:%SZ")

print(
    json.dumps(
        {
            "Version": 1,
            "AccessKeyId": f"AKIAKEY{idx}",
            "SecretAccessKey": f"SECRET{idx}",
            "SessionToken": f"TOKEN_{idx}",
            "Expiration": expiration,
        }
    )
)
