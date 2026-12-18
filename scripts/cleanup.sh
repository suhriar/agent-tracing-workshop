#!/usr/bin/env bash
# Delete everything the workshop made, then undo Transaction Search.
set -euo pipefail
REGION="${AWS_REGION:?set AWS_REGION first (source workshop.env)}"

aws cloudformation delete-stack --region "$REGION" --stack-name agent-workshop
aws cloudformation wait stack-delete-complete --region "$REGION" --stack-name agent-workshop
echo "stack agent-workshop deleted"

./scripts/disable-transaction-search.sh
rm -rf out
echo "Custom metrics can't be deleted. They stop counting toward your bill once nothing new is sent to them."
