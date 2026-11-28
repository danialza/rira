#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [ -f ".venv/bin/activate" ]; then
  # shellcheck disable=SC1091
  source ".venv/bin/activate"
fi

for port in 8000 8001; do
  if lsof -nP -iTCP:"$port" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "❌ Port $port is already in use (old RiRA still running?). Stop it first: lsof -nP -iTCP:$port -sTCP:LISTEN"
    exit 1
  fi
done

bash "$ROOT_DIR/scripts/setup_demo_repo.sh"   # restores demo_company_repo git history on a fresh clone

if [ "${SKIP_SEED:-0}" = "1" ]; then
  echo "⏭️  SKIP_SEED=1 — keeping existing memory graph."
else
  echo "🌱 Seeding RiRA memory (Cognee / SimpleMemory)... (Cognee cognify can take ~1 min; use SKIP_SEED=1 to skip)"
  python3 -m orchestrator.seed_memory
fi

cleanup() {
  echo ""
  echo "🛑 Stopping RiRA backend services..."
  kill "${DEMO_PID:-}" "${ORCH_PID:-}" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "🛍️  Starting Demo App (/shop + /admin2009) on http://127.0.0.1:8001 ..."
python3 -m uvicorn demo_app.app:app --host 127.0.0.1 --port 8001 &
DEMO_PID=$!

echo "🧠 Starting RiRA Orchestrator on http://127.0.0.1:8000 ..."
python3 -m uvicorn orchestrator.main:app --host 127.0.0.1 --port 8000 &
ORCH_PID=$!

sleep 1.5
echo ""
echo "=================================================================="
echo "✅ RiRA Backend Ready!"
echo "   • RiRA Studio Console : http://127.0.0.1:8000/console  (Run on ANY real website or Mac app!)"
echo "   • MiniDesk & Incident : http://127.0.0.1:8000/mock/desk"
echo "   • Live Mac Context    : http://127.0.0.1:8000/mac/context"
echo "   • Demo Storefront     : http://127.0.0.1:8001/shop/orders/1042"
echo "   • 2009 Admin Panel    : http://127.0.0.1:8001/admin2009 (admin / admin2009)"
echo ""
echo "👉 Next terminals:"
echo "   1) Public URL for H   : cloudflared tunnel --url http://localhost:8001"
echo "   2) Electron Avatar    : cd avatar && npm install && npm start"
echo "=================================================================="
echo ""

wait
