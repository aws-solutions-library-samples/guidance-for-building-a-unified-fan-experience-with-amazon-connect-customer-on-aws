#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
# One-click deployment for automated Guidance validation.
#
# Runs without input on AWS CodeBuild (Linux container, aws/codebuild/amazonlinux-x86_64-standard:5.0).
# It follows the README deployment steps exactly. Nothing is sent: the demo address below receives no
# mail unless someone later runs a send command with its confirmation phrase.
#
# Allow at least 3 hours: on a new account the email domain verification and Predictive Insights
# training (1.5 to 2 hours in testing) are the long steps, and the script
# waits for training before it validates the push journeys.
set -euo pipefail

# ---------------------------------------------------------------- parameters
export AWS_REGION="us-east-1"
export AWS_DEFAULT_REGION="${AWS_REGION}"
REPO_URL="https://github.com/aws-solutions-library-samples/guidance-for-building-a-unified-fan-experience-with-amazon-connect-customer-profiles.git"
REPO_DIR="guidance-unified-fan-experience"
# Demo fans are labelled with plus-addressed variants of this address. The script never sends email
# or push (campaigns stay dormant and every check is a dry run), so a reserved placeholder is enough.
# Set FAN360_RECIPIENT to use your own address.
RECIPIENT="${FAN360_RECIPIENT:-deployments@example.com}"
# Deployment names must match ^[a-z][a-z0-9-]{1,19}$ and be unique per run.
export DEPLOYMENT_NAME="fan$(date -u +%m%d%H%M)"
# Pinned so an upstream release cannot change validation behavior. Update both together.
NODE_VERSION="v22.23.5"
NODE_SHA256="cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8"  # node-${NODE_VERSION}-linux-x64.tar.xz
BOTO3_VERSION="1.42.97"
# Every sport pack by default; set FAN360_SPORTS=rugby (or a comma-separated list) to deploy fewer.
export FAN360_SPORTS="${FAN360_SPORTS:-}"

echo "==> Deployment ${DEPLOYMENT_NAME} in ${AWS_REGION}"
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
echo "==> Account ${ACCOUNT_ID}"

# ---------------------------------------------------------------- tools
CURRENT_NODE=$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)
if [ "${CURRENT_NODE}" -lt 22 ] || [ "${CURRENT_NODE}" -gt 24 ]; then
  echo "==> Installing Node.js ${NODE_VERSION}"
  NODE_TARBALL="/tmp/node-${NODE_VERSION}-linux-x64.tar.xz"
  curl -fsSL -o "${NODE_TARBALL}" "https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-linux-x64.tar.xz"
  echo "${NODE_SHA256}  ${NODE_TARBALL}" | sha256sum -c -
  tar -xJf "${NODE_TARBALL}" -C /opt
  rm -f "${NODE_TARBALL}"
  export PATH="/opt/node-${NODE_VERSION}-linux-x64/bin:${PATH}"
fi
echo "==> Node.js $(node --version), Python $(python3 --version)"
python3 -m pip install --quiet "boto3==${BOTO3_VERSION}"

# ---------------------------------------------------------------- source
echo "==> Cloning ${REPO_URL}"
rm -rf "${REPO_DIR}"
# Clones the default branch on purpose: this harness validates the latest published code.
git clone --depth 1 "${REPO_URL}" "${REPO_DIR}"
cd "${REPO_DIR}"
npm ci
# The CDK app runs from compiled output, so build before any cdk command (bootstrap included).
npm run build

# ---------------------------------------------------------------- CDK bootstrap
CDK_BOOTSTRAP_STACK=$(aws cloudformation describe-stacks --region "${AWS_REGION}" \
  --query "Stacks[?StackName=='CDKToolkit'].StackName" --output text 2>/dev/null || true)
if [ -z "${CDK_BOOTSTRAP_STACK}" ] || [ "${CDK_BOOTSTRAP_STACK}" == "None" ]; then
  echo "==> CDK bootstrap not found in ${AWS_REGION}; bootstrapping"
  npx cdk bootstrap "aws://${ACCOUNT_ID}/${AWS_REGION}"
else
  echo "==> CDK is already bootstrapped in ${AWS_REGION}"
fi

# ---------------------------------------------------------------- deploy, stage 1
echo "==> Stage 1: infrastructure and data mappings"
FAN360_RECIPIENT="${RECIPIENT}" npm run deploy

# ---------------------------------------------------------------- sample fans
echo "==> Generating synthetic fans for all three sport packs"
npm run data
echo "==> Landing each sport's data (upload, AppFlow, Firehose); Transform and the fan pipeline run in AWS"
npm run land -- all --wait

# ---------------------------------------------------------------- deploy, stage 2
echo "==> Stage 2: recommendation data, recommender and training"
FAN360_RECIPIENT="${RECIPIENT}" npm run deploy

# ---------------------------------------------------------------- validation (dry run, sends nothing)
echo "==> Validating all six email journeys in dry-run mode"
python3 scripts/journey.py all all --recipient "${RECIPIENT}"
echo "==> Validating all three push journeys in dry-run mode"
python3 scripts/push.py all --recipient "${RECIPIENT}" --require-predictive

echo "==> Deployment ${DEPLOYMENT_NAME} validated. Clean up with: DEPLOYMENT_NAME=${DEPLOYMENT_NAME} npm run destroy"
