#!/usr/bin/env bash
# Turn on CloudWatch Transaction Search for this account and Region, so spans sent to
# the X-Ray OTLP endpoint land in the aws/spans log group.
#
# It's an account-level setting: every service in this account and Region that sends
# traces to X-Ray goes through it afterwards. The current state is saved to
# .transaction-search-before.json, and disable-transaction-search.sh puts it back.
#
#   INDEX_PERCENT=1 ./scripts/enable-transaction-search.sh     (1 is the free amount)
set -euo pipefail

REGION="${AWS_REGION:?set AWS_REGION first (source workshop.env)}"
INDEX_PERCENT="${INDEX_PERCENT:-1}"
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
STATE=.transaction-search-before.json

if [[ ! -f $STATE ]]; then
  aws xray get-trace-segment-destination --region "$REGION" --output json > /tmp/ts-dest.json
  aws xray get-indexing-rules --region "$REGION" --output json > /tmp/ts-rules.json
  python3 - "$STATE" <<'PY'
import json, sys
dest = json.load(open("/tmp/ts-dest.json"))
rules = json.load(open("/tmp/ts-rules.json")).get("IndexingRules", [])
pct = next((r["Rule"]["Probabilistic"]["DesiredSamplingPercentage"]
            for r in rules if r.get("Name") == "Default" and "Probabilistic" in r.get("Rule", {})), 1)
json.dump({"Destination": dest.get("Destination"), "Status": dest.get("Status"), "IndexPercent": pct}, open(sys.argv[1], "w"))
PY
  echo "saved the current setting to $STATE: $(cat $STATE)"
fi

if [[ $(python3 -c "import json;print(json.load(open('$STATE'))['Destination'])") == "CloudWatchLogs" ]]; then
  echo "Transaction Search was already on in $REGION. Leaving it as it is."
else
  aws logs put-resource-policy --region "$REGION" --policy-name AgentWorkshopTransactionSearch --policy-document "{
    \"Version\": \"2012-10-17\",
    \"Statement\": [{
      \"Sid\": \"TransactionSearchXRayAccess\",
      \"Effect\": \"Allow\",
      \"Principal\": {\"Service\": \"xray.amazonaws.com\"},
      \"Action\": \"logs:PutLogEvents\",
      \"Resource\": [
        \"arn:aws:logs:$REGION:$ACCOUNT:log-group:aws/spans:*\",
        \"arn:aws:logs:$REGION:$ACCOUNT:log-group:/aws/application-signals/data:*\"
      ],
      \"Condition\": {
        \"ArnLike\": {\"aws:SourceArn\": \"arn:aws:xray:$REGION:$ACCOUNT:*\"},
        \"StringEquals\": {\"aws:SourceAccount\": \"$ACCOUNT\"}
      }
    }]
  }" > /dev/null
  aws xray update-trace-segment-destination --region "$REGION" --destination CloudWatchLogs > /dev/null
  aws xray update-indexing-rule --region "$REGION" --name Default \
    --rule "{\"Probabilistic\": {\"DesiredSamplingPercentage\": $INDEX_PERCENT}}" > /dev/null
fi

aws xray get-trace-segment-destination --region "$REGION"
echo "Status PENDING is normal for a few minutes. AWS says spans can take up to 10 minutes to show up after enabling."
