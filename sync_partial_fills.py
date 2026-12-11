from datetime import datetime, timezone
import json
import os
import time
import requests
from alpaca.trading.client import TradingClient
from alpaca.trading.requests import (
    LimitOrderRequest,
    TakeProfitRequest,
    StopLossRequest,
    GetOrdersRequest,
)
from alpaca.trading.enums import OrderSide, TimeInForce, QueryOrderStatus, OrderClass

API_KEY = os.environ.get("ALPACA_API_KEY", "").strip()
SECRET_KEY = os.environ.get("ALPACA_SECRET_KEY", "").strip()

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

if not API_KEY or not SECRET_KEY:
    raise RuntimeError("Missing ALPACA_API_KEY or ALPACA_SECRET_KEY in environment variables.")

# نسب الهدف ووقف الخسارة محسوبة من متوسط سعر التنفيذ الفعلي
TAKE_PROFIT_PCT = 0.05
STOP_LOSS_PCT = 0.04
STATE_FILE = "partial_fill_state.json"


def send_telegram_message(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=15)
    except Exception as exc:
        print(f"[Telegram] Error: {exc}")


def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_state(state: dict) -> None:
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def sync_oco_exit_for_position(trading_client: TradingClient, pos, is_new_fill: bool) -> None:
    symbol = pos.symbol.strip().upper()
    pos_qty = int(float(pos.qty))
    avg_entry = round(float(pos.avg_entry_price), 2)

    if pos_qty < 1 or avg_entry <= 0:
        return

    # حساب الهدف (+5%) ووقف الخسارة (-4%) بناءً على سعر التنفيذ الفعلي في المحفظة
    new_tp = round(avg_entry * (1 + TAKE_PROFIT_PCT), 2)
    new_sl = round(avg_entry * (1 - STOP_LOSS_PCT), 2)

    # إلغاء أي أوامر بيع قديمة لنفس السهم قبل وضع أمر OCO الجديد
    open_orders = trading_client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.OPEN))
    old_sell_orders = [
        o for o in open_orders
        if getattr(o, "symbol", "").strip().upper() == symbol and o.side == OrderSide.SELL
    ]

    for old_ord in old_sell_orders:
        try:
            trading_client.cancel_order_by_id(old_ord.id)
        except Exception as exc:
            print(f"[Sync] Failed cancelling old order {old_ord.id}: {exc}")

    if old_sell_orders:
        time.sleep(1.5)

    oco_order = LimitOrderRequest(
        symbol=symbol,
        qty=pos_qty,
        side=OrderSide.SELL,
        time_in_force=TimeInForce.GTC,
        order_class=OrderClass.OCO,
        limit_price=new_tp,
        take_profit=TakeProfitRequest(limit_price=new_tp),
        stop_loss=StopLossRequest(stop_price=new_sl),
    )
    trading_client.submit_order(order_data=oco_order)

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    header = (
        "✅ تم تنفيذ أمر الشراء وتفعيل الهدف والستوب (Alpaca Paper)"
        if is_new_fill
        else "🔄 تحديث الهدف والستوب بعد تنفيذ كمية إضافية (Alpaca Paper)"
    )
    msg = (
        f"{header}\n"
        f"• السهم: {symbol}\n"
        f"• الكمية المنفذة: {pos_qty} سهم\n"
        f"• سعر التنفيذ الفعلي: ${avg_entry:,.2f}\n"
        f"• الهدف (+5% من التنفيذ): ${new_tp:,.2f}\n"
        f"• وقف الخسارة (-4% من التنفيذ): ${new_sl:,.2f}\n"
        f"• الوقت: {now_utc}"
    )
    print(msg)
    send_telegram_message(msg)


def main() -> None:
    trading_client = TradingClient(API_KEY, SECRET_KEY, paper=True)
    state = load_state()

    open_positions = trading_client.get_all_positions()
    open_orders = trading_client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.OPEN))

    active_symbols = {pos.symbol.strip().upper() for pos in open_positions}

    # تنظيف السجل من الصفقات التي أُغلقت بالفعل
    for saved_sym in list(state.keys()):
        if saved_sym not in active_symbols:
            state.pop(saved_sym, None)

    for pos in open_positions:
        symbol = pos.symbol.strip().upper()
        pos_qty = int(float(pos.qty))
        avg_entry = round(float(pos.avg_entry_price), 2)

        if pos_qty < 1:
            continue

        # فحص أوامر البيع المفتوحة حالياً لهذا السهم
        sell_orders = [
            o for o in open_orders
            if getattr(o, "symbol", "").strip().upper() == symbol and o.side == OrderSide.SELL
        ]
        protected_qty = max([int(float(getattr(o, "qty", 0) or 0)) for o in sell_orders], default=0)

        prev_info = state.get(symbol)

        # الحالة 1: السهم تم شراؤه للتو ولا يوجد له أي أمر هدف/ستوب بعد
        if protected_qty == 0:
            print(f"[Sync] Unprotected position detected for {symbol} ({pos_qty} shares @ ${avg_entry}).")
            sync_oco_exit_for_position(trading_client, pos, is_new_fill=True)
            state[symbol] = {"qty": pos_qty, "avg_entry": avg_entry}

        # الحالة 2: زادت الكمية المنفذة عن الكمية المحمية بأمر OCO الحالي (تنفيذ جزئي إضافي)
        elif pos_qty > protected_qty or (prev_info and prev_info.get("qty") != pos_qty):
            print(f"[Sync] Position qty changed for {symbol}: protected={protected_qty} -> actual={pos_qty}.")
            sync_oco_exit_for_position(trading_client, pos, is_new_fill=False)
            state[symbol] = {"qty": pos_qty, "avg_entry": avg_entry}

        else:
            print(f"[Sync] {symbol}: {pos_qty} shares @ ${avg_entry} already protected.")
            state[symbol] = {"qty": pos_qty, "avg_entry": avg_entry}

    save_state(state)


if __name__ == "__main__":
    main()
