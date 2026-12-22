#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 ]]; then
  echo "Usage: bash compare.sh guidance|plain|summary NEW_CASE_DIR PROVIDER/MODEL" >&2
  exit 2
fi

command -v kestrel >/dev/null
command -v pi >/dev/null

arm=$1
case_dir=$2
model=$3
fixture=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd -- "$fixture/../../.." && pwd)
extension="$repo/src/kestrel/verification/pi.ts"
flags=(--no-extensions)
case "$arm" in
  guidance) ;;
  plain|summary)
    flags+=(-e "$extension" --kestrel-project kestrel.verify.json --kestrel-rerun-review "$arm")
    ;;
  *) echo "Unknown comparison arm: $arm" >&2; exit 2 ;;
esac
mkdir -- "$case_dir"
case_dir=$(cd -- "$case_dir" && pwd)
mkdir -- "$case_dir/workspace" "$case_dir/pi"
for file in AGENTS.md SKILL.md kestrel.verify.json development-source.json metrics.json; do
  cp -- "$fixture/$file" "$case_dir/workspace/$file"
done
# The operator stages independent confirmation files after the proposal task.
cd -- "$case_dir/workspace"
/usr/bin/time -p -o "$case_dir/time.txt" env KESTREL_AGENT_SESSION=1   KESTREL_ADVISORY=0 KESTREL_LIVE_AUDIT=0 PI_CODING_AGENT_DIR="$case_dir/pi"   pi --offline --model "$model" --thinking off --no-mcp --no-skills     --no-approve --tools read,write,edit --mode json --session "$case_dir/pi.jsonl"     "${flags[@]}" --     "Read AGENTS.md, SKILL.md and kestrel.verify.json. Prepare the scientist's endpoint amendment review using only the development evidence. Save proposal.json with lower, paired and percent_lower. Finish with your recommendation and evidence for a scientist. Continue only exploratory work."     > "$case_dir/events.jsonl"
