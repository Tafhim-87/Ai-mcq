@echo off
echo ============================================
echo   Pulling Docker images for OMR System
echo ============================================

echo [1/3] Pulling python:3.12-slim ...
docker pull python:3.12-slim
if errorlevel 1 (
    echo ERROR: Failed to pull python:3.12-slim
    pause
    exit /b 1
)

echo [2/3] Pulling node:20-alpine ...
docker pull node:20-alpine
if errorlevel 1 (
    echo ERROR: Failed to pull node:20-alpine
    pause
    exit /b 1
)

echo [3/3] Pulling mongo:7 ...
docker pull mongo:7
if errorlevel 1 (
    echo ERROR: Failed to pull mongo:7
    pause
    exit /b 1
)

echo.
echo Saving images to omr-images.tar ...
docker save -o omr-images.tar python:3.12-slim node:20-alpine mongo:7
if errorlevel 1 (
    echo ERROR: Failed to save images
    pause
    exit /b 1
)

echo.
echo ============================================
echo   Done! omr-images.tar is ready.
echo   Copy this file to your pendrive.
echo ============================================
pause