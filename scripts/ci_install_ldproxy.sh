#!/usr/bin/env bash
# ldproxy for the esp32 legs, with the toolchain made whole first.
#
# The esp32 legs install no toolchain action: rust-toolchain.toml names the channel and its
# components, and the rustup shim installs what is missing the first time cargo is called.
# That first call was `cargo install ldproxy`, which is two shims' worth of on-demand
# installing — and on some runner images the channel is already there, half installed:
# "info: recovering from a partially installed toolchain … removing previous version of
# component … downloading 7 components … error: failed to install component:
# 'clippy-preview-…', detected conflict … rolling back changes". A retry walks the same
# recovery to the same rollback (2026-11-13 #568 and 2026-11-27 #574 cleared with a retry;
# 2026-12-20 #662 died on all three retries, twice in an hour).
#
# So the toolchain is made whole here, by one process, before cargo runs: installed as the
# file names it; and when rustup cannot (the conflict above), removed and installed again.
# Then ldproxy, under that toolchain, with the retry kept for whatever else may come.
set -euo pipefail
cd "$(dirname "$0")/.."

channel="$(sed -n 's/^channel *= *"\([^"]*\)"/\1/p' rust-toolchain.toml)"
[ -n "$channel" ] || { echo "rust-toolchain.toml names no channel" >&2; exit 1; }
whole=(--component rustfmt --component clippy --target thumbv7em-none-eabihf)

if ! rustup toolchain install "$channel" "${whole[@]}"; then
  echo "::warning::rustup could not make $channel whole (a component in a conflicting state on the runner image); removing it and installing it again" >&2
  rustup toolchain uninstall "$channel"
  rustup toolchain install "$channel" "${whole[@]}"
fi
rustup component list --installed --toolchain "$channel" | grep -E '^(clippy|rustfmt)-' >&2

for i in 1 2 3; do
  rustup run "$channel" cargo install ldproxy && exit 0
  echo "cargo install ldproxy failed (attempt $i)" >&2
  sleep 10
done
exit 1
