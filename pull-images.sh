#!/bin/bash
# Pull and save Docker images for OMR System
# Run: chmod +x pull-images.sh && ./pull-images.sh

set -e

echo "============================================"
echo "  Pulling Docker images for OMR System"
echo "============================================"

echo "[1/3] Pulling python:3.12-slim ..."
docker pull python:3.12-slim

echo "[2/3] Pulling node:20-alpine ..."
docker pull node:20-alpine

echo "[3/3] Pulling mongo:7 ..."
docker pull mongo:7

echo ""
echo "Saving images to omr-images.tar ..."
docker save -o omr-images.tar python:3.12-slim node:20-alpine mongo:7

echo ""
echo "============================================"
echo "  Done! omr-images.tar is ready."
echo "  Copy this file to your pendrive."
echo "============================================"