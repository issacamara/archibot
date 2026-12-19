#!/usr/bin/env bash
# Create or update the issue labels required by docs/operating-guide.md.
# Usage: bash scripts/setup_labels.sh [OWNER/NAME]   (needs an authenticated gh CLI)
set -euo pipefail
repo=()
[ $# -ge 1 ] && repo=(--repo "$1")
create() { gh label create "$1" --description "$2" --color "$3" --force "${repo[@]}"; }
for phase in intake business ux-ui architect orchestrator implementation qa release operations defect-triage; do
  create "phase:$phase" "Current accountable lifecycle owner" 1d76db
done
for kind in feature bug maintenance; do create "type:$kind" "Kind of work" 5319e7; done
for level in easy medium hard; do create "complexity:$level" "Implementation complexity" fbca04; done
create "lane:fast" "Fast-lane issue delivered directly against development" 0e8a16
create "epic" "Epic tracking issue" b60205
