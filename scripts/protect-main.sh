#!/usr/bin/env bash
# Applies the repository settings and the `main` branch ruleset described in CONTRIBUTING.md.
# Idempotent: re-running updates the existing ruleset instead of creating a duplicate.
#
# Note: GitHub only enforces rulesets on private repositories for paid plans (Pro/Team).
# On the free plan, run this again right after the repository is made public.
#
# Usage: scripts/protect-main.sh [owner/repo]
set -euo pipefail

REPO="${1:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}"
RULESET_NAME="protect-main"

echo "Configuring $REPO ..."

# Squash-merge only, and delete head branches after merge.
gh api -X PATCH "repos/$REPO" \
  -F allow_squash_merge=true -F allow_merge_commit=false -F allow_rebase_merge=false \
  -F delete_branch_on_merge=true -f squash_merge_commit_title=PR_TITLE \
  -f squash_merge_commit_message=PR_BODY >/dev/null
echo "  merge settings: squash only, auto-delete branches"

# These must match the job names in .github/workflows/ci.yml.
read -r -d '' RULESET <<JSON || true
{
  "name": "$RULESET_NAME",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
  "rules": [
    { "type": "deletion" },
    { "type": "non_fast_forward" },
    { "type": "pull_request",
      "parameters": {
        "required_approving_review_count": 0,
        "dismiss_stale_reviews_on_push": true,
        "require_code_owner_review": false,
        "require_last_push_approval": false,
        "required_review_thread_resolution": true,
        "allowed_merge_methods": ["squash"]
      } },
    { "type": "required_status_checks",
      "parameters": {
        "strict_required_status_checks_policy": true,
        "required_status_checks": [
          { "context": "python (tests, map validation, generated files)" },
          { "context": "lint (ruff, clang-format)" },
          { "context": "cpp (MSVC Win32)" },
          { "context": "cpp (MinGW i686)" }
        ]
      } }
  ]
}
JSON

if ! LIST=$(gh api "repos/$REPO/rulesets" 2>&1); then
  if grep -q "Upgrade to GitHub Pro" <<<"$LIST"; then
    echo "  ruleset NOT applied: GitHub requires Pro/Team for rulesets on private repositories." >&2
    echo "  Re-run this script after making the repository public." >&2
    exit 2
  fi
  echo "$LIST" >&2
  exit 1
fi
EXISTING=$(gh api "repos/$REPO/rulesets" --jq ".[] | select(.name==\"$RULESET_NAME\") | .id")
if [[ -n "$EXISTING" ]]; then
  echo "$RULESET" | gh api -X PUT "repos/$REPO/rulesets/$EXISTING" --input - >/dev/null
  echo "  ruleset '$RULESET_NAME' updated (id $EXISTING)"
else
  echo "$RULESET" | gh api -X POST "repos/$REPO/rulesets" --input - >/dev/null
  echo "  ruleset '$RULESET_NAME' created"
fi
