#!/usr/bin/env bash
# ==============================================================================
# Gemini Prism — Automated GitHub Issue Creator for Planned Connectors
# ==============================================================================
set -euo pipefail

REPO="pedroccorreia/gemini-prism"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
ISSUES_DIR="${ROOT_DIR}/.github/issues"

PUBLISH=0
TARGET_ARG=""

usage() {
  echo "Usage: bash scripts/create_github_issues.sh [--publish] [issue_key]"
  echo ""
  echo "Defaults to dry-run mode (prints planned issues without contacting GitHub)."
  echo "  --publish     Create issues on GitHub via authenticated gh CLI or GITHUB_TOKEN/GH_TOKEN."
  echo "  -h, --help    Show this help message."
  echo "  issue_key     Optional issue key (01..05 or 1..5). Defaults to all issues."
}

while [ $# -gt 0 ]; do
  case "$1" in
    --publish)
      PUBLISH=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    -*)
      echo "Error: Unknown flag '$1'. Use --publish or --help." >&2
      exit 1
      ;;
    *)
      if [ -n "${TARGET_ARG}" ]; then
        echo "Error: Unexpected extra argument '$1'. Only one issue key may be specified." >&2
        exit 1
      fi
      TARGET_ARG="$1"
      shift
      ;;
  esac
done

echo "================================================================="
echo "  Prism Connector Feature Requests — GitHub Issue Publisher"
echo "  Target Repository: ${REPO}"
echo "================================================================="

declare -A ISSUES
ISSUES["01"]="feat(connector): Support Atlassian Confluence Data Connector|enhancement,connector,priority:p1,atlassian|${ISSUES_DIR}/01_confluence_connector.md"
ISSUES["02"]="feat(connector): Support Slack Enterprise Data Connector|enhancement,connector,priority:p2,collaboration|${ISSUES_DIR}/02_slack_connector.md"
ISSUES["03"]="feat(connector): Support HubSpot CRM Data Connector|enhancement,connector,priority:p3,crm|${ISSUES_DIR}/03_hubspot_connector.md"
ISSUES["04"]="feat(connector): Support Google Cloud Identity / Workspace People Directory Connector|enhancement,connector,priority:p4,google-workspace,identity|${ISSUES_DIR}/04_people_directory_connector.md"
ISSUES["05"]="feat(onboarding): Interactive Connector Onboarding Wizard & Input Variable Configuration Engine|enhancement,onboarding,cli,wizard,priority:p0|${ISSUES_DIR}/05_interactive_connector_onboarding.md"

if [ -n "${TARGET_ARG}" ]; then
  if [[ "${TARGET_ARG}" =~ ^[0-9]+$ ]]; then
    KEY=$(printf "%02d" "$((10#${TARGET_ARG}))")
  else
    echo "Error: Unknown issue key '${TARGET_ARG}'. Available keys: 01, 02, 03, 04, 05" >&2
    exit 1
  fi
  if [ -z "${ISSUES[${KEY}]:-}" ]; then
    echo "Error: Unknown issue key '${TARGET_ARG}'. Available keys: 01, 02, 03, 04, 05" >&2
    exit 1
  fi
  TARGET_KEYS=("${KEY}")
else
  TARGET_KEYS=("01" "02" "03" "04" "05")
fi

dry_run() {
  echo ">>> DRY-RUN mode: no GitHub issues will be created (pass --publish to create)."
  echo ""
  for key in "${TARGET_KEYS[@]}"; do
    IFS="|" read -r title labels file <<< "${ISSUES[$key]}"
    echo "[DRY-RUN] Issue ${key}:"
    echo "  Title:  ${title}"
    echo "  Labels: ${labels}"
    echo "  Body:   ${file}"
    echo ""
  done
  if [ -n "${TARGET_ARG}" ]; then
    echo "To publish, run: bash scripts/create_github_issues.sh --publish ${TARGET_ARG}"
  else
    echo "To publish, run: bash scripts/create_github_issues.sh --publish"
  fi
}

if [ "${PUBLISH}" -ne 1 ]; then
  dry_run
  exit 0
fi

create_via_gh() {
  echo ">>> Authenticated GitHub CLI detected. Creating issues..."
  for key in "${TARGET_KEYS[@]}"; do
    IFS="|" read -r title labels file <<< "${ISSUES[$key]}"
    echo "Creating Issue [Priority P${key#0}]: ${title}..."
    gh issue create \
      --repo "${REPO}" \
      --title "${title}" \
      --body-file "${file}" \
      --label "${labels}"
  done
  echo ">>> Successfully created issues on GitHub!"
}

create_via_curl() {
  local token="$1"
  echo ">>> GITHUB_TOKEN detected. Creating issues via GitHub REST API..."
  for key in "${TARGET_KEYS[@]}"; do
    IFS="|" read -r title labels file <<< "${ISSUES[$key]}"
    echo "Creating Issue [Priority P${key#0}]: ${title}..."
    body_content=$(cat "${file}")
    
    # Extract labels into JSON array
    IFS="," read -ra label_arr <<< "${labels}"
    labels_json="[]"
    for l in "${label_arr[@]}"; do
      labels_json=$(python3 -c "import json, sys; arr=json.loads(sys.argv[1]); arr.append(sys.argv[2]); print(json.dumps(arr))" "${labels_json}" "${l}")
    done

    payload=$(python3 -c "import json, sys; print(json.dumps({'title': sys.argv[1], 'body': sys.argv[2], 'labels': json.loads(sys.argv[3])}))" "${title}" "${body_content}" "${labels_json}")

    curl -s -f -X POST \
      -H "Authorization: token ${token}" \
      -H "Accept: application/vnd.github.v3+json" \
      "https://api.github.com/repos/${REPO}/issues" \
      -d "${payload}" > /dev/null
  done
  echo ">>> Successfully created issues via REST API!"
}

# 1. Check if gh CLI is authenticated
if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
  create_via_gh
  exit 0
fi

# 2. Check if GITHUB_TOKEN or GH_TOKEN is in environment
if [ -n "${GITHUB_TOKEN:-}" ]; then
  create_via_curl "${GITHUB_TOKEN}"
  exit 0
fi

if [ -n "${GH_TOKEN:-}" ]; then
  create_via_curl "${GH_TOKEN}"
  exit 0
fi

# 3. If neither, print interactive instructions
echo ""
echo "Notice: Neither 'gh' authentication nor GITHUB_TOKEN was detected in this environment."
echo ""
echo "To publish automatically, either:"
if [ -n "${TARGET_ARG}" ]; then
  echo "  1) Run: gh auth login"
  echo "     Then rerun: bash scripts/create_github_issues.sh --publish ${TARGET_ARG}"
  echo "  OR"
  echo "  2) Run: export GITHUB_TOKEN=<your_github_token>"
  echo "     Then rerun: bash scripts/create_github_issues.sh --publish ${TARGET_ARG}"
else
  echo "  1) Run: gh auth login"
  echo "     Then rerun: bash scripts/create_github_issues.sh --publish"
  echo "  OR"
  echo "  2) Run: export GITHUB_TOKEN=<your_github_token>"
  echo "     Then rerun: bash scripts/create_github_issues.sh --publish"
fi
echo ""
echo "Or create directly using GitHub CLI:"
echo "-----------------------------------------------------------------"
for key in "${TARGET_KEYS[@]}"; do
  IFS="|" read -r title labels file <<< "${ISSUES[$key]}"
  echo "gh issue create --repo ${REPO} --title \"${title}\" --body-file \"${file}\" --label \"${labels}\""
done
echo "-----------------------------------------------------------------"
