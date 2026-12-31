#!/usr/bin/env bash
# Starts the offline stub S3 server and writes a temporary AWS config pointing
# at scripts/refresh_test/credential_process.py. Usage:
#   eval "$(scripts/refresh_test/start_stub.sh)"
#   build/release/test/unittest test/sql/cloud/s3_secret_refresh_offline.test
#   kill "$DELTA_REFRESH_STUB_PID"
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
DUCKDB_BIN="${DUCKDB_BIN:-$REPO_ROOT/build/release/duckdb}"

STATE_DIR="$(mktemp -d)"
TABLE_DIR="$STATE_DIR/tbl"
mkdir -p "$TABLE_DIR"

"$DUCKDB_BIN" -unsigned -no-agent -c "
  ATTACH '$TABLE_DIR' AS d (TYPE delta);
  CREATE TABLE d.d AS SELECT i AS id, 'row_' || i::VARCHAR AS label FROM range(5) t(i);
" >/dev/null

PYTHON_BIN="$(python3 -c 'import sys; print(sys.executable)')"
chmod +x "$SCRIPT_DIR/credential_process.py"
cat >"$STATE_DIR/aws_config" <<EOF
[profile delta_refresh_test]
region = us-east-1
credential_process = $PYTHON_BIN $SCRIPT_DIR/credential_process.py $STATE_DIR
EOF

PORT_FILE="$STATE_DIR/port"
python3 "$SCRIPT_DIR/stub_s3_server.py" "$TABLE_DIR" "$PORT_FILE" >/dev/null 2>&1 &
STUB_PID=$!

for _ in $(seq 1 50); do
  if [ -s "$PORT_FILE" ]; then
    break
  fi
  sleep 0.1
done
PORT="$(cat "$PORT_FILE")"

echo "export DELTA_REFRESH_STUB_PID=$STUB_PID"
echo "export DELTA_REFRESH_STATE_DIR=$STATE_DIR"
echo "export DELTA_S3_REFRESH_ENDPOINT=127.0.0.1:$PORT"
echo "export AWS_CONFIG_FILE=$STATE_DIR/aws_config"
echo "export AWS_SHARED_CREDENTIALS_FILE=$STATE_DIR/nonexistent_credentials"
echo "export AWS_EC2_METADATA_DISABLED=true"
echo "export AWS_REGION=us-east-1"
