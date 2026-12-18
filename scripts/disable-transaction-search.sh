#!/usr/bin/env bash
# Put Transaction Search back the way enable-transaction-search.sh found it.
# If it was off before the workshop, traces go back to X-Ray and the resource policy is removed.
#
#   ./scripts/disable-transaction-search.sh                 keeps the aws/spans log group
#   DELETE_SPANS=yes ./scripts/disable-transaction-search.sh  also deletes aws/spans (permanent)
set -euo pipefail

REGION="${AWS_REGION:?set AWS_REGION first (source workshop.env)}"
STATE=.transaction-search-before.json
[[ -f $STATE ]] || { echo "$STATE not found: this script only undoes what enable-transaction-search.sh did here."; exit 1; }

BEFORE=$(python3 -c "import json;print(json.load(open('$STATE'))['Destination'])")
PCT=$(python3 -c "import json;print(json.load(open('$STATE'))['IndexPercent'])")

aws xray update-indexing-rule --region "$REGION" --name Default \
  --rule "{\"Probabilistic\": {\"DesiredSamplingPercentage\": $PCT}}" > /dev/null

if [[ $BEFORE == "CloudWatchLogs" ]]; then
  echo "Transaction Search was on before the workshop. Leaving it on."
else
  aws xray update-trace-segment-destination --region "$REGION" --destination XRay > /dev/null
  aws logs delete-resource-policy --region "$REGION" --policy-name AgentWorkshopTransactionSearch || true
  if [[ ${DELETE_SPANS:-no} == "yes" ]]; then
    aws logs delete-log-group --region "$REGION" --log-group-name aws/spans || true
    echo "deleted aws/spans"
  else
    echo "aws/spans is still there. Delete it with DELETE_SPANS=yes, or in the console."
  fi
fi
aws xray get-trace-segment-destination --region "$REGION"
rm -f "$STATE"
