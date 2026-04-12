#!/bin/bash
# FILE: deploy.sh
# Runs on the VPS when GitHub triggers a webhook push event.
# Pulls latest code, rebuilds the Docker image, and restarts the container.

set -e

APP_DIR="/root/Web-based-HOA-Management-System"
IMAGE_NAME="hoahub"
CONTAINER_NAME="hoahub_app"
LOG_FILE="/var/log/hoahub-deploy.log"

echo "======================================" | tee -a "$LOG_FILE"
echo "Deploy started: $(date)" | tee -a "$LOG_FILE"

# 1. Pull latest code
echo "[1/4] Pulling latest code from GitHub..." | tee -a "$LOG_FILE"
cd "$APP_DIR"
git pull origin main 2>&1 | tee -a "$LOG_FILE"

# 2. Rebuild Docker image
echo "[2/4] Building Docker image..." | tee -a "$LOG_FILE"
docker build -t "$IMAGE_NAME:latest" . 2>&1 | tee -a "$LOG_FILE"

# 3. Stop and remove old container
echo "[3/4] Stopping old container..." | tee -a "$LOG_FILE"
docker stop "$CONTAINER_NAME" 2>/dev/null || true
docker rm "$CONTAINER_NAME" 2>/dev/null || true

# 4. Start new container (reads config from docker-compose on VPS)
echo "[4/4] Starting new container..." | tee -a "$LOG_FILE"
cd "$APP_DIR"
docker compose up -d 2>&1 | tee -a "$LOG_FILE"

echo "Deploy finished: $(date)" | tee -a "$LOG_FILE"
echo "======================================" | tee -a "$LOG_FILE"
