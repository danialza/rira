"""Single public FastAPI Demo App serving /shop, /admin2009 (no-API legacy panel), and /internal/reset."""

from __future__ import annotations

import hmac
import os
import sqlite3
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(dotenv_path=None, override: bool = False) -> bool:  # type: ignore[misc]
        return False
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")

APP_DIR = Path(__file__).resolve().parent
DB_PATH = APP_DIR / "demo_shop.sqlite"
SEED_SQL_PATH = APP_DIR / "seed.sql"

ADMIN_USER = os.getenv("PANEL_ADMIN_USER", "admin")
ADMIN_PASS = os.getenv("PANEL_ADMIN_PASS", "admin2009")
DEMO_TOKEN = os.getenv("PANEL_DEMO_LOGIN_TOKEN", "milo-demo-admin-token-2026")
SESSION_COOKIE = "admin2009_auth"
SESSION_VALUE = "authenticated_operator_2009"

app = FastAPI(title="NorthStar Demo Shop & 2009 Admin Panel", docs_url=None, redoc_url=None)
templates = Jinja2Templates(directory=str(APP_DIR / "templates"))


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def reset_database() -> None:
    sql = SEED_SQL_PATH.read_text(encoding="utf-8")
    with get_conn() as conn:
        conn.executescript(sql)
        conn.commit()


def ensure_database() -> None:
    if not DB_PATH.exists():
        reset_database()
        return
    with get_conn() as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='orders'"
        ).fetchone()
        if not row:
            reset_database()


@app.on_event("startup")
def _startup() -> None:
    ensure_database()


def fetch_order(order_id: str) -> dict | None:
    ensure_database()
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        return dict(row) if row else None


def fetch_all_orders() -> list[dict]:
    ensure_database()
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM orders ORDER BY order_id ASC").fetchall()
        return [dict(r) for r in rows]


def is_admin_authenticated(request: Request) -> bool:
    cookie_val = request.cookies.get(SESSION_COOKIE, "")
    if hmac.compare_digest(cookie_val, SESSION_VALUE):
        return True
    token_q = request.query_params.get("token", "")
    if DEMO_TOKEN and token_q and hmac.compare_digest(token_q, DEMO_TOKEN):
        return True
    return False


def attach_cookie_if_token(request: Request, response: HTMLResponse | RedirectResponse):
    token_q = request.query_params.get("token", "")
    if DEMO_TOKEN and token_q and hmac.compare_digest(token_q, DEMO_TOKEN):
        response.set_cookie(SESSION_COOKIE, SESSION_VALUE, httponly=True, samesite="lax")
    return response


@app.get("/health")
def health() -> dict:
    ensure_database()
    return {"ok": True, "service": "demo_app"}


@app.get("/")
def index() -> RedirectResponse:
    return RedirectResponse(url="/shop/orders/1042", status_code=302)


# -------------------- /shop (Customer Storefront with 2 Intentional Bugs) --------------------


@app.get("/shop", response_class=HTMLResponse)
def shop_root(request: Request):
    orders = fetch_all_orders()
    active_order = fetch_order("1042") or (orders[-1] if orders else None)
    return templates.TemplateResponse(
        request=request,
        name="shop_home.html",
        context={"orders": orders, "active_order": active_order},
    )


@app.get("/shop/orders/{order_id}", response_class=HTMLResponse)
def shop_order_page(request: Request, order_id: str):
    order = fetch_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail=f"Order #{order_id} not found")
    return templates.TemplateResponse(
        request=request,
        name="shop_order.html",
        context={"order": order},
    )


@app.get("/shop/internal/poll/{order_id}")
def shop_poll_order_state(order_id: str) -> JSONResponse:
    """Read-only UI reactive poll so the open storefront highlights green once admin2009 updates SQLite."""
    order = fetch_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return JSONResponse(
        {
            "order_id": order["order_id"],
            "delivery_address": order["delivery_address"],
            "updated_via": order["updated_via"],
            "updated_version": order["updated_version"],
        }
    )


# -------------------- /admin2009 (Legacy HTML Backoffice — NO Order API!) --------------------


@app.get("/admin2009")
def admin_root(request: Request) -> RedirectResponse:
    if is_admin_authenticated(request):
        resp = RedirectResponse(url="/admin2009/orders", status_code=302)
        return attach_cookie_if_token(request, resp)
    return RedirectResponse(url="/admin2009/login", status_code=302)


@app.get("/admin2009/login", response_class=HTMLResponse)
def admin_login_page(request: Request):
    if is_admin_authenticated(request):
        resp = RedirectResponse(url="/admin2009/orders", status_code=302)
        return attach_cookie_if_token(request, resp)
    return templates.TemplateResponse(
        request=request,
        name="admin_login.html",
        context={"error": None},
    )


@app.post("/admin2009/login")
def admin_login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
):
    if hmac.compare_digest(username.strip(), ADMIN_USER) and hmac.compare_digest(password, ADMIN_PASS):
        resp = RedirectResponse(url="/admin2009/orders", status_code=303)
        resp.set_cookie(SESSION_COOKIE, SESSION_VALUE, httponly=True, samesite="lax")
        return resp
    return templates.TemplateResponse(
        request=request,
        name="admin_login.html",
        context={"error": "ACCESS DENIED — Invalid Operator ID or Password."},
        status_code=401,
    )


@app.get("/admin2009/logout")
def admin_logout() -> RedirectResponse:
    resp = RedirectResponse(url="/admin2009/login", status_code=302)
    resp.delete_cookie(SESSION_COOKIE)
    return resp


@app.get("/admin2009/orders", response_class=HTMLResponse)
def admin_orders_list(request: Request):
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin2009/login", status_code=302)
    orders = fetch_all_orders()
    resp = templates.TemplateResponse(
        request=request,
        name="admin_orders.html",
        context={"orders": orders},
    )
    return attach_cookie_if_token(request, resp)


@app.get("/admin2009/orders/{order_id}", response_class=HTMLResponse)
def admin_order_detail(request: Request, order_id: str, saved: int = 0):
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin2009/login", status_code=302)
    order = fetch_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order record not found")
    resp = templates.TemplateResponse(
        request=request,
        name="admin_order_detail.html",
        context={"order": order, "edit_mode": False, "saved": bool(saved)},
    )
    return attach_cookie_if_token(request, resp)


@app.get("/admin2009/orders/{order_id}/edit", response_class=HTMLResponse)
def admin_order_edit_page(request: Request, order_id: str):
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin2009/login", status_code=302)
    order = fetch_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order record not found")
    resp = templates.TemplateResponse(
        request=request,
        name="admin_order_detail.html",
        context={"order": order, "edit_mode": True, "saved": False},
    )
    return attach_cookie_if_token(request, resp)


@app.post("/admin2009/orders/{order_id}/edit")
def admin_order_edit_submit(
    request: Request,
    order_id: str,
    delivery_address: str = Form(...),
):
    if not is_admin_authenticated(request):
        return RedirectResponse(url="/admin2009/login", status_code=302)
    order = fetch_order(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order record not found")

    cleaned = delivery_address.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="Delivery address cannot be empty")

    with get_conn() as conn:
        conn.execute(
            """
            UPDATE orders
            SET delivery_address = ?,
                updated_via = 'admin2009',
                updated_version = updated_version + 1
            WHERE order_id = ?
            """,
            (cleaned, order_id),
        )
        conn.commit()

    return RedirectResponse(url=f"/admin2009/orders/{order_id}?saved=1", status_code=303)


# -------------------- Instant Reset Endpoint (0.1s) --------------------


@app.post("/internal/reset")
@app.post("/reset")
def internal_reset() -> dict:
    reset_database()
    order = fetch_order("1042")
    return {"ok": True, "order_1042": order}


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("DEMO_APP_PORT", "8001"))
    host = os.getenv("DEMO_APP_HOST", "127.0.0.1")
    uvicorn.run("demo_app.app:app", host=host, port=port, reload=False)
