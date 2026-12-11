from datetime import datetime, timezone
import glob
import os
import time
import pandas as pd
import requests
from alpaca.common.exceptions import APIError
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockLatestTradeRequest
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

# تم التفعيل للتنفيذ الفعلي على حساب Paper Trading
DRY_RUN = False

MAX_OPEN_TRADES = 2
ALLOCATION_PER_TRADE = 0.50

# أقصى نسبة فوق سعر الدعم المسموح الشراء عندها (1.5%)
MAX_BUY_ABOVE_SUPPORT_PCT = 0.015

# استخدام 97% من ميزانية الصفقة لتوفير هامش أمان
SAFE_BUDGET_FACTOR = 0.97

# نسب الهدف ووقف الخسارة محسوبة من سعر التنفيذ الفعلي
TAKE_PROFIT_PCT = 0.05
STOP_LOSS_PCT = 0.04

# مهلة قصيرة بعد إرسال أمر الشراء لالتقاط التنفيذ الفوري أو الجزئي
INITIAL_FILL_WAIT_SEC = 5

PREFERRED_EXCEL_FILE = "US_Scanner_Report.xlsx"


def send_telegram_message(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[Telegram] Skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set.")
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
    }
    try:
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code == 200:
            print("[Telegram] Notification sent successfully.")
        else:
            print(f"[Telegram] Failed ({resp.status_code}): {resp.text}")
    except Exception as exc:
        print(f"[Telegram] Error sending message: {exc}")


def find_scanner_excel() -> str:
    if os.path.exists(PREFERRED_EXCEL_FILE):
        return PREFERRED_EXCEL_FILE

    matches = glob.glob("US_*.xlsx")
    if not matches:
        raise FileNotFoundError("No US_Scanner_Report.xlsx or US_*.xlsx file found in repository.")
    matches.sort(reverse=True)
    return matches[0]


def get_latest_market_price(
    data_client: StockHistoricalDataClient,
    symbol: str,
    fallback_price: float,
) -> float:
    try:
        request = StockLatestTradeRequest(symbol_or_symbols=symbol)
        latest_trades = data_client.get_stock_latest_trade(request)
        trade = latest_trades.get(symbol)
        if trade and getattr(trade, "price", None):
            price = float(trade.price)
            if price > 0:
                return round(price, 2)
    except Exception as exc:
        print(
            f"[Price Warning] Could not fetch live market price for {symbol}, "
            f"falling back to Support/Entry Price (${fallback_price:,.2f}): {exc}"
        )
    return fallback_price


def place_exit_orders(
    trading_client: TradingClient,
    symbol: str,
    qty: int,
    avg_entry_price: float,
) -> tuple[float, float]:
    # حساب الهدف (+5%) ووقف الخسارة (-4%) بناءً على سعر التنفيذ الفعلي تماماً
    target_price = round(avg_entry_price * (1 + TAKE_PROFIT_PCT), 2)
    stop_price = round(avg_entry_price * (1 - STOP_LOSS_PCT), 2)

    oco_order = LimitOrderRequest(
        symbol=symbol,
        qty=qty,
        side=OrderSide.SELL,
        time_in_force=TimeInForce.GTC,
        order_class=OrderClass.OCO,
        limit_price=target_price,
        take_profit=TakeProfitRequest(limit_price=target_price),
        stop_loss=StopLossRequest(stop_price=stop_price),
    )
    trading_client.submit_order(order_data=oco_order)
    return target_price, stop_price


def main():
    trading_client = TradingClient(API_KEY, SECRET_KEY, paper=True)
    data_client = StockHistoricalDataClient(API_KEY, SECRET_KEY)

    account = trading_client.get_account()
    open_positions = trading_client.get_all_positions()
    open_orders = trading_client.get_orders(filter=GetOrdersRequest(status=QueryOrderStatus.OPEN))

    equity = float(account.equity)
    cash = float(account.cash)

    open_position_symbols = {pos.symbol.strip().upper() for pos in open_positions}
    pending_order_symbols = {
        order.symbol.strip().upper()
        for order in open_orders
        if getattr(order, "symbol", None)
    }

    active_symbols = open_position_symbols | pending_order_symbols
    current_active_count = len(active_symbols)

    print(f"Account Status   : {account.status}")
    print(f"Equity           : ${equity:,.2f}")
    print(f"Cash             : ${cash:,.2f}")
    print(f"Open Positions   : {len(open_positions)}")
    print(f"Pending Orders   : {len(open_orders)}")
    print(f"Active / Max     : {current_active_count} / {MAX_OPEN_TRADES}")

    available_slots = MAX_OPEN_TRADES - current_active_count
    if available_slots <= 0:
        print("Max open/active trades (2) reached. No new orders will be placed.")
        return

    excel_path = find_scanner_excel()
    print(f"Reading Excel    : {excel_path}")
    df = pd.read_excel(excel_path)

    required_cols = ["Ticker", "Entry Price", "Status"]
    missing = [col for col in required_cols if col not in df.columns]
    if missing:
        raise ValueError(f"Missing required columns: {missing}")

    df["Status_Clean"] = df["Status"].astype(str).str.strip().str.lower()
    open_signals = df[df["Status_Clean"].str.startswith("open")].copy()

    if open_signals.empty:
        print("No Open signals found in Excel.")
        return

    budget_per_trade = equity * ALLOCATION_PER_TRADE
    safe_budget_per_trade = budget_per_trade * SAFE_BUDGET_FACTOR
    print(f"Budget per trade (50%): ${budget_per_trade:,.2f} | Safe budget (97%): ${safe_budget_per_trade:,.2f}")

    executed_count = 0
    sent_messages: list[str] = []

    for _, row in open_signals.iterrows():
        if executed_count >= available_slots:
            break

        ticker = str(row["Ticker"]).strip().upper()
        if not ticker or ticker in active_symbols:
            print(f"Skip {ticker}: already has an open position or pending order.")
            continue

        try:
            support_price = round(float(row["Entry Price"]), 2)
        except (TypeError, ValueError):
            print(f"Skip {ticker}: invalid Entry/Support price value.")
            continue

        if support_price <= 0:
            print(f"Skip {ticker}: invalid support price ({support_price}).")
            continue

        max_buy_price = round(support_price * (1 + MAX_BUY_ABOVE_SUPPORT_PCT), 2)
        live_price = get_latest_market_price(data_client, ticker, support_price)

        if live_price > max_buy_price:
            print(
                f"Skip {ticker}: current price (${live_price:,.2f}) exceeds max buy zone "
                f"(+1.5% above support ${support_price:,.2f} => ${max_buy_price:,.2f})."
            )
            continue

        limit_buy_price = min(live_price, max_buy_price)

        qty = int(safe_budget_per_trade // limit_buy_price)
        if qty < 1:
            print(f"Skip {ticker}: safe budget ${safe_budget_per_trade:,.2f} < 1 share (${limit_buy_price:,.2f}).")
            continue

        order_cost = qty * limit_buy_price
        if order_cost > cash:
            print(f"Skip {ticker}: insufficient cash (${cash:,.2f}) for ${order_cost:,.2f}.")
            continue

        print("-" * 50)
        print(f"Symbol         : {ticker}")
        print(f"Support Price  : ${support_price:,.2f}")
        print(f"Max Buy (+1.5%): ${max_buy_price:,.2f}")
        print(f"Live Price     : ${live_price:,.2f}")
        print(f"Limit Buy Price: ${limit_buy_price:,.2f}")
        print(f"Qty            : {qty}")
        print(f"Est. Safe Cost : ${order_cost:,.2f}")

        if DRY_RUN:
            est_tp = round(limit_buy_price * (1 + TAKE_PROFIT_PCT), 2)
            est_sl = round(limit_buy_price * (1 - STOP_LOSS_PCT), 2)
            print(f"[DRY_RUN = True] Simulated GTC Limit Buy @ ${limit_buy_price:,.2f} | TP: ${est_tp:,.2f} | SL: ${est_sl:,.2f}")
            executed_count += 1
        else:
            try:
                buy_order = LimitOrderRequest(
                    symbol=ticker,
                    qty=qty,
                    side=OrderSide.BUY,
                    time_in_force=TimeInForce.GTC,
                    limit_price=limit_buy_price,
                )
                submitted = trading_client.submit_order(order_data=buy_order)
                order_id = submitted.id
                print(f"[SENT] GTC Limit Buy ID: {order_id} | Status: {submitted.status}")

                time.sleep(INITIAL_FILL_WAIT_SEC)
                current_order = trading_client.get_order_by_id(order_id)
                filled_qty = int(float(getattr(current_order, "filled_qty", 0) or 0))
                raw_fill_price = getattr(current_order, "filled_avg_price", None)

                now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

                if filled_qty >= 1 and raw_fill_price:
                    actual_fill_price = round(float(raw_fill_price), 2)
                    target_price, stop_price = place_exit_orders(
                        trading_client=trading_client,
                        symbol=ticker,
                        qty=filled_qty,
                        avg_entry_price=actual_fill_price,
                    )
                    remaining_qty = qty - filled_qty
                    remaining_note = (
                        f"• المتبقي المعلّق (GTC @ ${limit_buy_price:,.2f}): {remaining_qty} سهم\n"
                        if remaining_qty > 0
                        else "• تم تنفيذ كامل الكمية.\n"
                    )
                    msg = (
                        f"✅ تم تنفيذ أمر الشراء وتفعيل الهدف والستوب (Alpaca Paper)\n"
                        f"• السهم: {ticker}\n"
                        f"• الدعم: ${support_price:,.2f} | حد الشراء: ${limit_buy_price:,.2f}\n"
                        f"• المنفذ حالياً: {filled_qty} من {qty} سهم بسعر تنفيذ فعلي ${actual_fill_price:,.2f}\n"
                        f"{remaining_note}"
                        f"• الهدف (+5% من التنفيذ): ${target_price:,.2f}\n"
                        f"• وقف الخسارة (-4% من التنفيذ): ${stop_price:,.2f}\n"
                        f"• التاريخ والوقت: {now_utc}"
                    )
                else:
                    msg = (
                        f"⏳ تم وضع أمر شراء معلّق GTC (Alpaca Paper)\n"
                        f"• السهم: {ticker}\n"
                        f"• الكمية المطلوبة: {qty} سهم\n"
                        f"• سعر الحد الأقصى للشراء: ${limit_buy_price:,.2f} (الدعم: ${support_price:,.2f})\n"
                        f"• ملاحظة: سيتم احتساب الهدف (+5%) والستوب (-4%) من سعر التنفيذ الفعلي وإرسال إشعار فور التنفيذ.\n"
                        f"• التاريخ والوقت: {now_utc}"
                    )

                sent_messages.append(msg)
                cash -= order_cost
                active_symbols.add(ticker)
                executed_count += 1
            except APIError as api_err:
                print(f"Skip {ticker}: Alpaca APIError -> {api_err}")
                continue
            except Exception as exc:
                print(f"Skip {ticker}: unexpected error -> {exc}")
                continue

    if sent_messages:
        full_notification = "\n\n".join(sent_messages)
        send_telegram_message(full_notification)


if __name__ == "__main__":
    main()
