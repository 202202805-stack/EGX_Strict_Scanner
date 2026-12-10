from datetime import datetime, timezone
import json
import os
import time
import requests
from alpaca.trading.client import TradingClient
from alpaca.trading.requests import LimitOrderRequest, StopOrderRequest, GetOrdersRequest
from alpaca.trading.enums import OrderSide, TimeInForce, QueryOrderStatus

API_KEY = os.environ.get("ALPACA_API_KEY", "").strip()
SECRET_KEY = os.environ.get("ALPACA_SECRET_KEY", "").strip()

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

if not API_KEY or not SECRET_KEY:
    raise RuntimeError("Missing ALPACA_API_KEY or ALPACA_SECRET_KEY in environment variables.")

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


def update_exit_orders_for_symbol(trading_client: TradingClient, symbol: str) -> None:
    symbol = symbol.strip().upper()
    time.sleep(1)

    try:
        pos = trading_client.get_open_position(symbol)
    except Exception:
        print(f"[PartialSync] No open position found for {symbol}, skipping.")
        return

    pos_qty = int(float(pos.qty))
    avg_entry = round(float(pos.avg_entry_price), 2)
    if pos_qty < 1 or avg_entry <= 0:
        return

    new_tp = round(avg_entry * (1 + TAKE_PROFIT_PCT), 2)
    new_sl = round(avg_entry * (1 - STOP_LOSS_PCT), 2)

    open_orders = trading_client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.OPEN))
    old_sell_orders = [
        o for o in open_orders
        if getattr(o, "symbol", "").strip().upper() == symbol and o.side == OrderSide.SELL
    ]

    for old_ord in old_sell_orders:
        try:
            trading_client.cancel_order_by_id(old_ord.id)
        except Exception as exc:
            print(f"[PartialSync] Failed cancelling order {old_ord.id}: {exc}")

    time.sleep(1)

    trading_client.submit_order(
        order_data=LimitOrderRequest(
            symbol=symbol,
            qty=pos_qty,
            side=OrderSide.SELL,
            time_in_force=TimeInForce.GTC,
            limit_price=new_tp,
        )
    )
    trading_client.submit_order(
        order_data=StopOrderRequest(
            symbol=symbol,
            qty=pos_qty,
            side=OrderSide.SELL,
            time_in_force=TimeInForce.GTC,
            stop_price=new_sl,
        )
    )

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    msg = (
        f"🔄 تحديث بعد تنفيذ جزء إضافي/متبقي (Alpaca Paper)\n"
        f"• السهم: {symbol}\n"
        f"• إجمالي الكمية الحالية: {pos_qty} سهم\n"
        f"• متوسط سعر الشراء المدمج: ${avg_entry:,.2f}\n"
        f"• الهدف المحدث (+5%): ${new_tp:,.2f}\n"
        f"• وقف الخسارة المحدث (-4%): ${new_sl:,.2f}\n"
        f"• الوقت: {now_utc}"
    )
    print(msg)
    send_telegram_message(msg)


def main() -> None:
    trading_client = TradingClient(API_KEY, SECRET_KEY, paper=True)
    state = load_state()

    # جلب أوامر الشراء المفتوحة فقط لمعرفة هل يوجد تنفيذ جزئي قيد الانتظار
    open_buy_orders = trading_client.get_orders(
        filter=GetOrdersRequest(status=QueryOrderStatus.OPEN, side=[OrderSide.BUY])
    )

    active_partial_orders: dict[str, dict] = {}
    for order in open_buy_orders:
        order_id = str(getattr(order, "id", ""))
        symbol = str(getattr(order, "symbol", "")).strip().upper()
        total_qty = int(float(getattr(order, "qty", 0) or 0))
        filled_qty = int(float(getattr(order, "filled_qty", 0) or 0))

        # أمر شراء منفذ جزئياً ولسه له باقي معلق
        if 0 < filled_qty < total_qty:
            active_partial_orders[order_id] = {
                "symbol": symbol,
                "filled_qty": filled_qty,
                "total_qty": total_qty,
            }

    # التحقق من الأوامر التي كانت مسجلة كتنفيذ جزئي سابقاً وربما اكتملت الآن (filled_qty == total_qty)
    tracked_ids_to_check = [
        oid for oid, info in state.items() if oid not in active_partial_orders
    ]

    for oid in tracked_ids_to_check:
        info = state[oid]
        symbol = info.get("symbol", "").strip().upper()
        prev_filled = int(info.get("filled_qty", 0))
        try:
            updated_order = trading_client.get_order_by_id(oid)
            curr_filled = int(float(getattr(updated_order, "filled_qty", 0) or 0))
            if curr_filled > prev_filled and symbol:
                print(f"[PartialComplete] {symbol} ({oid}): filled increased {prev_filled} -> {curr_filled}")
                update_exit_orders_for_symbol(trading_client, symbol)
        except Exception as exc:
            print(f"[PartialSync] Error checking tracked order {oid}: {exc}")
        finally:
            state.pop(oid, None)

    # لو مفيش أي تنفيذ جزئي حالي ومفيش أي أوامر مكتملة كانت متابعة -> خروج فوري بدون أي عمل
    if not active_partial_orders:
        save_state(state)
        print("[PartialSync] No active partial fills. Exiting immediately.")
        return

    # فحص الأوامر ذات التنفيذ الجزئي النشط: هل زادت الكمية المنفذة عن آخر مرة؟
    for oid, info in active_partial_orders.items():
        symbol = info["symbol"]
        curr_filled = info["filled_qty"]
        prev_filled = int(state.get(oid, {}).get("filled_qty", -1))

        if prev_filled == -1:
            # أول مرة نرصد هذا التنفيذ الجزئي؛ نسجل حالته ونحدّث الأوامر لو كان هناك كمية جديدة
            state[oid] = {"symbol": symbol, "filled_qty": curr_filled}
            update_exit_orders_for_symbol(trading_client, symbol)
        elif curr_filled > prev_filled:
            print(f"[PartialProgress] {symbol} ({oid}): filled increased {prev_filled} -> {curr_filled}")
            state[oid] = {"symbol": symbol, "filled_qty": curr_filled}
            update_exit_orders_for_symbol(trading_client, symbol)
        else:
            print(f"[PartialSync] {symbol} ({oid}): still {curr_filled}/{info['total_qty']} (no change yet).")

    save_state(state)


if __name__ == "__main__":
    main()
