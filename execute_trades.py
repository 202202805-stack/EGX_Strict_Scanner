from datetime import datetime, timezone
import glob
import os
import pandas as pd
import requests
from alpaca.common.exceptions import APIError
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockLatestTradeRequest
from alpaca.trading.client import TradingClient
from alpaca.trading.requests import MarketOrderRequest, TakeProfitRequest, StopLossRequest, GetOrdersRequest
from alpaca.trading.enums import OrderSide, TimeInForce, QueryOrderStatus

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
            f"falling back to Entry Price (${fallback_price:,.2f}): {exc}"
        )
    return fallback_price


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

    required_cols = ["Ticker", "Entry Price", "Target Price", "Stop Loss", "Status"]
    missing = [col for col in required_cols if col not in df.columns]
    if missing:
        raise ValueError(f"Missing required columns: {missing}")

    df["Status_Clean"] = df["Status"].astype(str).str.strip().str.lower()
    open_signals = df[df["Status_Clean"].str.startswith("open")].copy()

    if open_signals.empty:
        print("No Open signals found in Excel.")
        return

    budget_per_trade = equity * ALLOCATION_PER_TRADE
    print(f"Budget per trade (50%): ${budget_per_trade:,.2f}")

    executed_count = 0
    sent_messages = []

    for _, row in open_signals.iterrows():
        if executed_count >= available_slots:
            break

        ticker = str(row["Ticker"]).strip().upper()
        if not ticker or ticker in active_symbols:
            print(f"Skip {ticker}: already has an open position or pending order.")
            continue

        try:
            entry_price = round(float(row["Entry Price"]), 2)
            target_price = round(float(row["Target Price"]), 2)
            stop_loss = round(float(row["Stop Loss"]), 2)
        except (TypeError, ValueError):
            print(f"Skip {ticker}: invalid price values.")
            continue

        if entry_price <= 0 or target_price <= entry_price or stop_loss >= entry_price:
            print(f"Skip {ticker}: invalid price levels (Entry={entry_price}, Target={target_price}, Stop={stop_loss}).")
            continue

        live_price = get_latest_market_price(data_client, ticker, entry_price)
        if stop_loss >= (live_price - 0.01):
            print(f"Skip {ticker}: stop_loss (${stop_loss:,.2f}) is not below current market price (${live_price:,.2f}).")
            continue

        if target_price <= (live_price + 0.01):
            print(f"Skip {ticker}: target_price (${target_price:,.2f}) is not above current market price (${live_price:,.2f}).")
            continue

        qty = int(budget_per_trade // live_price)
        if qty < 1:
            print(f"Skip {ticker}: allocated ${budget_per_trade:,.2f} < 1 share (${live_price:,.2f}).")
            continue

        order_cost = qty * live_price
        if order_cost > cash:
            print(f"Skip {ticker}: insufficient cash (${cash:,.2f}) for ${order_cost:,.2f}.")
            continue

        print("-" * 50)
        print(f"Symbol      : {ticker}")
        print(f"Qty         : {qty}")
        print(f"Est. Cost   : ${order_cost:,.2f}")
        print(f"Live Price  : ${live_price:,.2f} (Signal Entry: ${entry_price:,.2f})")
        print(f"Target      : ${target_price:,.2f}")
        print(f"Stop Loss   : ${stop_loss:,.2f}")

        if DRY_RUN:
            print("[DRY_RUN = True] Order simulated only.")
            executed_count += 1
        else:
            try:
                bracket_order = MarketOrderRequest(
                    symbol=ticker,
                    qty=qty,
                    side=OrderSide.BUY,
                    time_in_force=TimeInForce.DAY,
                    order_class="bracket",
                    take_profit=TakeProfitRequest(limit_price=target_price),
                    stop_loss=StopLossRequest(stop_price=stop_loss),
                )
                response = trading_client.submit_order(order_data=bracket_order)
                print(f"[SENT] Order ID: {response.id} | Status: {response.status}")

                now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                msg = (
                    f"✅ تم إرسال أمر شراء (Alpaca Paper)\n"
                    f"• السهم: {ticker}\n"
                    f"• الكمية: {qty} سهم\n"
                    f"• السعر التقريبي وقت التنفيذ: ${live_price:,.2f}\n"
                    f"• الهدف (Target): ${target_price:,.2f}\n"
                    f"• وقف الخسارة (Stop Loss): ${stop_loss:,.2f}\n"
                    f"• التكلفة التقديرية: ${order_cost:,.2f}\n"
                    f"• حالة الأمر: {response.status}\n"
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
