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
                data = json.load(f)
                if isinstance(data, dict):
                    data.setdefault("positions", {})
                    data.setdefault("notified_sell_ids", [])
                    return data
        except Exception:
            pass
    return {"positions": {}, "notified_sell_ids": []}


def save_state(state: dict) -> None:
    # الاحتفاظ بآخر 100 أمر بيع تم الإشعار عنه فقط لمنع تضخم الملف
    if len(state.get("notified_sell_ids", [])) > 100:
        state["notified_sell_ids"] = state["notified_sell_ids"][-100:]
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


def check_closed_sell_orders(trading_client: TradingClient, state: dict) -> None:
    """
    فحص أوامر البيع المغلقة (المنفذة) وإرسال إشعار تليجرام عند ضرب الهدف أو وقف الخسارة.
    """
    notified_ids = set(state.get("notified_sell_ids", []))
    positions_history = state.get("positions", {})

    closed_orders = trading_client.get_orders(
        filter=GetOrdersRequest(status=QueryOrderStatus.CLOSED, limit=30)
    )

    # تهيئة القائمة في أول تشغيل حتى لا يرسل إشعارات لصفقات قديمة جداً من الأسابيع الماضية
    if not notified_ids and not os.path.exists(STATE_FILE):
        for o in closed_orders:
            if getattr(o, "side", None) == OrderSide.SELL:
                notified_ids.add(str(o.id))
        state["notified_sell_ids"] = list(notified_ids)
        return

    for order in reversed(closed_orders):
        oid = str(getattr(order, "id", ""))
        if not oid or oid in notified_ids:
            continue

        if getattr(order, "side", None) != OrderSide.SELL:
            continue

        filled_qty = int(float(getattr(order, "filled_qty", 0) or 0))
        raw_sell_price = getattr(order, "filled_avg_price", None)

        # تجاهل الأوامر الملغاة التي لم يُنفذ منها شيء
        if filled_qty < 1 or not raw_sell_price:
            notified_ids.add(oid)
            continue

        symbol = str(getattr(order, "symbol", "")).strip().upper()
        sell_price = round(float(raw_sell_price), 2)
        order_type_str = str(getattr(order, "type", "")).lower()

        # استرجاع سعر الشراء المسجل لحساب الربح أو الخسارة بدقة
        saved_pos = positions_history.get(symbol, {})
        entry_price = float(saved_pos.get("avg_entry", 0) or 0)

        if "stop" in order_type_str:
            reason_title = "🛑 تم تفعيل وقف الخسارة (Stop Loss)"
        elif "limit" in order_type_str:
            reason_title = "🎯 تم تحقيق الهدف (Take Profit)"
        else:
            reason_title = "🔔 تم إغلاق الصفقة (بيع)"

        pnl_line = ""
        if entry_price > 0:
            pnl_pct = ((sell_price - entry_price) / entry_price) * 100
            pnl_usd = (sell_price - entry_price) * filled_qty
            sign = "+" if pnl_usd >= 0 else ""
            pnl_line = (
                f"• سعر الشراء الفعلي: ${entry_price:,.2f}\n"
                f"• صافي النتيجة: {sign}${pnl_usd:,.2f} ({sign}{pnl_pct:.2f}%)\n"
            )

        filled_at = getattr(order, "filled_at", None)
        time_str = (
            filled_at.strftime("%Y-%m-%d %H:%M UTC")
            if hasattr(filled_at, "strftime")
            else datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        )

        msg = (
            f"{reason_title} (Alpaca Paper)\n"
            f"• السهم: {symbol}\n"
            f"• الكمية المباعة: {filled_qty} سهم\n"
            f"• سعر البيع الفعلي: ${sell_price:,.2f}\n"
            f"{pnl_line}"
            f"• وقت التنفيذ: {time_str}"
        )
        print(msg)
        send_telegram_message(msg)
        notified_ids.add(oid)

    state["notified_sell_ids"] = list(notified_ids)


def main() -> None:
    trading_client = TradingClient(API_KEY, SECRET_KEY, paper=True)
    state = load_state()

    # 1. فحص الصفقات المغلقة (تحقيق الهدف أو وقف الخسارة) وإرسال إشعاراتها أولاً
    check_closed_sell_orders(trading_client, state)

    positions_state = state.setdefault("positions", {})
    open_positions = trading_client.get_all_positions()
    open_orders = trading_client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.OPEN))

    active_symbols = {pos.symbol.strip().upper() for pos in open_positions}

    # تنظيف سجل المراكز المفتوحة من الصفقات التي أُغلقت بالفعل
    for saved_sym in list(positions_state.keys()):
        if saved_sym not in active_symbols:
            positions_state.pop(saved_sym, None)

    # 2. فحص الصفقات المفتوحة (الشراء) وتفعيل أو تحديث أوامر الحماية OCO
    for pos in open_positions:
        symbol = pos.symbol.strip().upper()
        pos_qty = int(float(pos.qty))
        avg_entry = round(float(pos.avg_entry_price), 2)

        if pos_qty < 1:
            continue

        sell_orders = [
            o for o in open_orders
            if getattr(o, "symbol", "").strip().upper() == symbol and o.side == OrderSide.SELL
        ]
        protected_qty = max([int(float(getattr(o, "qty", 0) or 0)) for o in sell_orders], default=0)
        prev_info = positions_state.get(symbol)

        if protected_qty == 0:
            print(f"[Sync] Unprotected position detected for {symbol} ({pos_qty} shares @ ${avg_entry}).")
            sync_oco_exit_for_position(trading_client, pos, is_new_fill=True)
            positions_state[symbol] = {"qty": pos_qty, "avg_entry": avg_entry}

        elif pos_qty > protected_qty or (prev_info and prev_info.get("qty") != pos_qty):
            print(f"[Sync] Position qty changed for {symbol}: protected={protected_qty} -> actual={pos_qty}.")
            sync_oco_exit_for_position(trading_client, pos, is_new_fill=False)
            positions_state[symbol] = {"qty": pos_qty, "avg_entry": avg_entry}

        else:
            print(f"[Sync] {symbol}: {pos_qty} shares @ ${avg_entry} already protected.")
            positions_state[symbol] = {"qty": pos_qty, "avg_entry": avg_entry}

    save_state(state)


if __name__ == "__main__":
    main()
