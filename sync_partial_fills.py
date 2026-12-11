from datetime import datetime, timezone
import os
import time
import requests
from alpaca.common.exceptions import APIError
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

TAKE_PROFIT_PCT = 0.05
STOP_LOSS_PCT = 0.04


def send_telegram_message(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": text}, timeout=15)
    except Exception as exc:
        print(f"[Telegram] Error: {exc}")


def submit_oco_exit(
    trading_client: TradingClient,
    symbol: str,
    qty: int,
    avg_entry: float,
) -> tuple[float, float]:
    new_tp = round(avg_entry * (1 + TAKE_PROFIT_PCT), 2)
    new_sl = round(avg_entry * (1 - STOP_LOSS_PCT), 2)

    oco_order = LimitOrderRequest(
        symbol=symbol,
        qty=qty,
        side=OrderSide.SELL,
        time_in_force=TimeInForce.GTC,
        order_class=OrderClass.OCO,
        take_profit=TakeProfitRequest(limit_price=new_tp),
        stop_loss=StopLossRequest(stop_price=new_sl),
    )
    trading_client.submit_order(order_data=oco_order)
    return new_tp, new_sl


def main() -> None:
    trading_client = TradingClient(API_KEY, SECRET_KEY, paper=True)

    open_positions = trading_client.get_all_positions()
    if not open_positions:
        print("[Sync] No open positions found.")
        return

    open_orders = trading_client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.OPEN))

    for pos in open_positions:
        symbol = pos.symbol.strip().upper()
        pos_qty = int(float(pos.qty))
        avg_entry = round(float(pos.avg_entry_price), 2)

        if pos_qty < 1 or avg_entry <= 0:
            continue

        # 1. التحقق من عدم وجود أمر شراء مفتوح لنفس السهم لتجنب رفض Wash Trade من Alpaca
        pending_buys = [
            o for o in open_orders
            if getattr(o, "symbol", "").strip().upper() == symbol and o.side == OrderSide.BUY
        ]
        if pending_buys:
            print(f"[Sync] {symbol}: Still has a pending BUY order. Waiting for full fill before placing exits.")
            continue

        # 2. التحقق مما إذا كان السهم يمتلك بالفعل أوامر بيع (هدف/ستوب) تغطي كامل الكمية
        existing_sells = [
            o for o in open_orders
            if getattr(o, "symbol", "").strip().upper() == symbol and o.side == OrderSide.SELL
        ]
        covered_qty = sum(int(float(getattr(o, "qty", 0) or 0)) for o in existing_sells)

        if existing_sells and covered_qty >= pos_qty:
            print(f"[Sync] {symbol}: Exit orders already active for {pos_qty} shares.")
            continue

        # 3. إلغاء أي أوامر بيع قديمة غير مكتملة الكمية إن وجدت
        for old_ord in existing_sells:
            try:
                trading_client.cancel_order_by_id(old_ord.id)
                time.sleep(1)
            except Exception as exc:
                print(f"[Sync] Error cancelling old order {old_ord.id}: {exc}")

        # 4. حساب الهدف والستوب من سعر التنفيذ الفعلي وإرسالهما للمنصة بصيغة OCO
        try:
            new_tp, new_sl = submit_oco_exit(trading_client, symbol, pos_qty, avg_entry)
            now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            msg = (
                f"🎯 تم ربط الهدف ووقف الخسارة بسعر التنفيذ الفعلي (Alpaca Paper)\n"
                f"• السهم: {symbol}\n"
                f"• الكمية المنفذة: {pos_qty} سهم\n"
                f"• سعر التنفيذ الفعلي: ${avg_entry:,.2f}\n"
                f"• الهدف المحسوب (+5%): ${new_tp:,.2f}\n"
                f"• وقف الخسارة المحسوب (-4%): ${new_sl:,.2f}\n"
                f"• الوقت: {now_utc}"
            )
            print(msg)
            send_telegram_message(msg)
        except APIError as api_err:
            print(f"[Sync Error] {symbol}: Alpaca rejected OCO order -> {api_err}")
        except Exception as exc:
            print(f"[Sync Error] {symbol}: Unexpected error -> {exc}")


if __name__ == "__main__":
    main()
