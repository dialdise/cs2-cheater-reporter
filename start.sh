#!/bin/bash
set -e

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"

echo ""
echo "╔══════════════════════════════════════╗"
echo "║    CS2 CHEATER REPORTER - STARTUP    ║"
echo "╚══════════════════════════════════════╝"
echo ""

# Kill anything already on these ports
echo "[0/4] Clearing ports 8000 and 5173..."
lsof -ti:8000 | xargs kill -9 2>/dev/null && echo "      Killed process on :8000" || echo "      Port 8000 is free"
lsof -ti:5173 | xargs kill -9 2>/dev/null && echo "      Killed process on :5173" || echo "      Port 5173 is free"

# Backend setup
echo "[1/4] Setting up Python backend..."
cd "$ROOT_DIR"
if [ ! -d "venv" ]; then
  python3 -m venv venv
  echo "      Created virtual environment"
fi
source venv/bin/activate
pip install -r requirements.txt -q
echo "      Dependencies installed"

# Frontend setup
echo "[2/4] Setting up frontend..."
cd "$ROOT_DIR/frontend"
if [ ! -d "node_modules" ]; then
  npm install --silent
fi
echo "      Node modules ready"

# Start backend
echo "[3/4] Starting FastAPI backend on :8000..."
cd "$ROOT_DIR/backend"
uvicorn main:app --host 0.0.0.0 --port 8000 --reload &
BACKEND_PID=$!
echo "      Backend PID: $BACKEND_PID"

sleep 2

# Start frontend
echo "[4/4] Starting React frontend on :5173..."
cd "$ROOT_DIR/frontend"
npm run dev &
FRONTEND_PID=$!

echo ""
echo "✅ App running!"
echo "   Frontend: http://localhost:5173"
echo "   Backend:  http://localhost:8000"
echo "   API Docs: http://localhost:8000/docs"
echo ""
echo "⚙️  First time? Go to Settings and add your Steam API key."
echo "   Get one free at: https://steamcommunity.com/dev/apikey"
echo ""
echo "Press Ctrl+C to stop all servers"
echo ""

trap "echo ''; echo 'Shutting down...'; kill $BACKEND_PID $FRONTEND_PID 2>/dev/null; exit" INT TERM
wait
