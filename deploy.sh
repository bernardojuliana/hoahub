#!/bin/bash
# FILE: deploy.sh
# Runs on the VPS when GitHub triggers a webhook push event.
# Pulls latest code, rebuilds the Docker image, and restarts the container.

set -e

APP_DIR="/root/Web-based-HOA-Management-System"
COMPOSE_DIR="/docker/web-based-hoa-management-system"
CONTAINER_NAME="hoahub_app"
LOG_FILE="/var/log/hoahub-deploy.log"

echo "======================================" | tee -a "$LOG_FILE"
echo "Deploy started: $(date)" | tee -a "$LOG_FILE"

# 1. Pull latest code
echo "[1/4] Pulling latest code from GitHub..." | tee -a "$LOG_FILE"
cd "$APP_DIR"
git pull origin main 2>&1 | tee -a "$LOG_FILE"

# 2. Rebuild and restart only the app container via compose
echo "[2/3] Rebuilding app container..." | tee -a "$LOG_FILE"
cd "$COMPOSE_DIR"
docker compose build app 2>&1 | tee -a "$LOG_FILE"

# 3. Restart app (keeps db and nginx running)
echo "[3/3] Restarting app container..." | tee -a "$LOG_FILE"
docker compose up -d --no-deps app 2>&1 | tee -a "$LOG_FILE"

echo "Deploy finished: $(date)" | tee -a "$LOG_FILE"
echo "======================================" | tee -a "$LOG_FILE"
