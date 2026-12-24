#!/usr/bin/env bash
set -euo pipefail

wheel_name='fubon_neo-2.5.0-cp37-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl'
wheel_url="https://files.pythonhosted.org/packages/46/00/71d01a3f4780b6560c6462e6fe345b61c98b40aafbf089847957b03888a2/${wheel_name}"
wheel_sha256='eba2b632b0c963d806b77dc06b4996fd4478435a7f61cc4c2dbd0fb1daa0c4c6'
wheel_dir="$(mktemp -d "${RUNNER_TEMP:?RUNNER_TEMP is required}/fubon-neo.XXXXXX")"
trap 'rm -rf -- "$wheel_dir"' EXIT
wheel_path="$wheel_dir/$wheel_name"

curl --fail --location --retry 3 "$wheel_url" --output "$wheel_path"
printf '%s  %s\n' "$wheel_sha256" "$wheel_path" | sha256sum --check -
python -m pip install --disable-pip-version-check "$wheel_path"
python - <<'PY'
from importlib.metadata import version
from fubon_neo.sdk import FubonSDK
from fubon_neo.fugle_marketdata.rest.base_rest import FugleAPIError

installed = version("fubon-neo")
if installed != "2.5.0":
    raise SystemExit(f"Unexpected Fubon Neo SDK version: {installed}")
print(f"Fubon Neo SDK {installed}: pipeline imports OK")
PY
