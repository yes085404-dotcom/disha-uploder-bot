#!/bin/bash
telegram-bot-api --api-id="$API_ID" --api-hash="$API_HASH" --local --dir=/tmp/tg --http-port=8081 &
sleep 2
python bot.py
