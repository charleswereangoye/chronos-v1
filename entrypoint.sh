#!/bin/sh
set -e
echo "Starting Telegram Orchestrator..."
exec python orchestrator/telegram_orchestrator.py
