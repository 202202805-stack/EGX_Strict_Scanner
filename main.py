import yfinance as yf
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
import os
import sys
import requests
from concurrent.futures import ProcessPoolExecutor, as_completed

# --- الإعدادات الفنية ---
LOOKBACK = 7           
SENSITIVITY = 0.02     
MIN_DAYS_GAP = 20      
REJECTION_POWER = 0.16 
TARGET_PROFIT = 0.05   
STOP_LOSS = 0.04       

# 🚨 الفلتر: أقصى نسبة مئوية مسموح بها لإغلاق يوم اللمس بعيداً عن الدعم (1.5%)
MAX_ENTRY_SLIPPAGE = 0.015 

# ⏱️ فترة الحظر (بالأيام) عند إلغاء الإشارة بسبب الانزلاق السعري العالي
SLIPPAGE_COOLDOWN_DAYS = 3

# 🚨 شرط انتهاء صلاحية الدعم زمنيًا (3 سنوات تداول = 756 شمعة)
MAX_SUPPORT_AGE_BARS = 252 * 3

# قائمة الأسهم الأمريكية
us_stocks = [
    # التكنولوجيا وأشباه الموصلات والذكاء الاصطناعي
    "AAPL", "MSFT", "NVDA", "GOOGL", "GOOG", "AMZN", "META", "TSLA", "AVGO", "ORCL",
    "AMD", "INTC", "QCOM", "TXN", "MU", "AMAT", "LRCX", "KLAC", "MRVL", "ADI",
    "NXPI", "ON", "MCHP", "SMCI", "ARM", "ASML", "TSM", "DELL", "HPQ", "HPE",
    "CRM", "ADBE", "NOW", "INTU", "PANW", "CRWD", "FTNT", "ZS", "NET", "DDOG",
    "SNOW", "MDB", "PLTR", "TEAM", "WDAY", "HUBS", "OKTA", "SPLK", "DOCU", "ZM",
    "UBER", "LYFT", "ABNB", "DASH", "BKNG", "EXPE", "SHOP", "SQ", "PYPL", "COIN",
    "HOOD", "AFRM", "SOFI", "UPST", "RBLX", "U", "EA", "TTWO", "NFLX", "DIS",
    "WBD", "PARA", "ROKU", "SPOT", "PINS", "SNAP", "RDDT", "TTD", "APP", "IOT",
    "PATH", "AI", "SOUN", "BBAI", "IONQ", "RGTI", "QBTS", "SMR", "OKLO", "VST",
    "CEG", "NRG", "ANET", "CSCO", "JNPR", "FFIV", "NTAP", "WDC", "STX", "PSTG",
    "IBM", "ACN", "CTSH", "EPAM", "GDDY", "AKAM", "VRSN", "GEN", "CHKP", "CYBR",

    # البنوك والخدمات المالية والتأمين
    "JPM", "BAC", "WFC", "C", "GS", "MS", "BLK", "SCHW", "AXP", "V",
    "MA", "COF", "USB", "PNC", "TFC", "BK", "STT", "NTRS", "FITB", "RF",
    "HBAN", "KEY", "CFG", "MTB", "ZION", "CMA", "ALLY", "SYF", "DFS", "NU",
    "BRK-B", "PGR", "ALL", "TRV", "CB", "AIG", "MET", "PRU", "AFL", "HIG",
    "MMC", "AON", "AJG", "BRO", "ICE", "CME", "NDAQ", "CBOE", "SPGI", "MCO",
    "MSCI", "FDS", "FIS", "FI", "GPN", "AMP", "RJF", "TROW", "IVZ", "BEN",

    # الرعاية الصحية والأدوية والتكنولوجيا الحيوية
    "LLY", "UNH", "JNJ", "ABBV", "MRK", "PFE", "TMO", "ABT", "DHR", "AMGN",
    "GILD", "VRTX", "REGN", "BIIB", "MRNA", "BNTX", "ISRG", "SYK", "BSX", "MDT",
    "EW", "ZBH", "BAX", "BDX", "DXCM", "PODD", "ALGN", "IDXX", "A", "IQV",
    "CI", "ELV", "HUM", "CVS", "MCK", "CAH", "COR", "HCA", "THC", "UHS",
    "ZTS", "VTRS", "TEVA", "INCY", "EXAS", "NBIX", "SRPT", "ALNY", "BMRN", "HIMS",

    # الصناعة والطيران والدفاع والنقل
    "GE", "GEV", "HON", "UNP", "UPS", "FDX", "CAT", "DE", "BA", "LMT",
    "RTX", "NOC", "GD", "LHX", "TDG", "HEI", "TXT", "HWM", "ETN", "EMR",
    "ROK", "PH", "ITW", "MMM", "CMI", "PCAR", "URI", "PWR", "GWW", "FAST",
    "CARR", "OTIS", "TT", "JCI", "IR", "DOV", "XYL", "AME", "SWK", "SNA",
    "DAL", "UAL", "AAL", "LUV", "ALK", "JBLU", "CSX", "NSC", "JBHT", "ODFL",
    "XPO", "CHRW", "EXPD", "RCL", "CCL", "NCLH", "WM", "RSG", "WCN", "VRSK",

    # الطاقة والمواد الأساسية
    "XOM", "CVX", "COP", "EOG", "SLB", "MPC", "PSX", "VLO", "OXY", "DVN",
    "FANG", "HES", "HAL", "BKR", "KMI", "WMB", "OKE", "TRGP", "LNG", "EQT",
    "AR", "RRC", "APA", "MRO", "CTRA", "OVV", "MTDR", "PR", "CHRD", "SM",
    "LIN", "APD", "SHW", "ECL", "DD", "DOW", "LYB", "PPG", "NUE", "STLD",
    "CLF", "X", "AA", "FCX", "SCCO", "NEM", "GOLD", "AEM", "KGC", "PAAS",
    "ALB", "SQM", "LAC", "MP", "CF", "MOS", "NTR", "FMC", "CTVA", "IFF",

    # التجزئة والسلع الاستهلاكية والاتصالات والعقارات
    "WMT", "COST", "HD", "LOW", "TGT", "DG", "DLTR", "KR", "SYY", "PG",
    "KO", "PEP", "PM", "MO", "MDLZ", "KHC", "GIS", "K", "CPB", "HSY",
    "CL", "KMB", "EL", "CHD", "CLX", "NKE", "LULU", "DECK", "CROX", "UAA",
    "TJX", "ROST", "BURL", "GAP", "ANF", "AEO", "URBN", "BBY", "TSCO", "ORLY",
    "AZO", "AAP", "KMX", "CVNA", "F", "GM", "RIVN", "LCID", "NIO", "XPEV",
    "MCD", "SBUX", "CMG", "YUM", "DPZ", "QSR", "DRI", "MAR", "HLT", "H",
    "T", "VZ", "TMUS", "CMCSA", "CHTR", "AMT", "PLD", "CCI", "EQIX", "DLR",
    "O", "SPG", "PSA", "WELL", "VTR", "AVB", "EQR", "ESS", "MAA", "IRM"
]


class SuppressStdOut:
    def __enter__(self):
        self._original_stderr = sys.stderr
        self.devnull = open(os.devnull, 'w')
        sys.stderr = self.devnull

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.devnull.close()
        sys.stderr = self._original_stderr


def find_steel_supports_optimized(df):
    lows = df['low'].values
    highs = df['high'].values
    opens = df['open'].values
    closes = df['close'].values
    segments = df['segment'].values
    pivots = []
    
    # تحديد القيعان (Fractals) بناءً على الـ Lookback المحدد
    for i in range(LOOKBACK, len(lows) - LOOKBACK):
        if lows[i] == min(lows[i-LOOKBACK : i+LOOKBACK+1]):
            pivots.append({'index': i, 'price': lows[i], 'segment': segments[i]})
    
    steel_levels = []
    for i in range(len(pivots)):
        for j in range(i):
            p1, p2 = pivots[j], pivots[i]
            
            # شرط التجزئة: يجب أن يكون القاعان في نفس شريحة التجزئة
            if p1['segment'] != p2['segment']:
                continue
                
            price_diff = abs(p1['price'] - p2['price']) / p1['price']
            time_diff = p2['index'] - p1['index']
            
            # التحقق من شروط التقارب السعري والفارق الزمني الكافي بين القاعين
            if price_diff <= SENSITIVITY and time_diff >= MIN_DAYS_GAP:
                
                # --- 🚨 التعديل الثالث (الجزء الوقائي): منع اعتماد الدعم إذا كسرت الشموع البينية مستوى الدعم ---
                inter_opens = opens[p1['index'] + 1 : p2['index']]
                inter_closes = closes[p1['index'] + 1 : p2['index']]
                inter_bodies_low = np.minimum(inter_opens, inter_closes)
                
                support_level = p1['price']
                
                if len(inter_bodies_low) > 0 and np.any(inter_bodies_low < support_level):
                    continue
                # ------------------------------------------------------------------
                
                inter_high = max(highs[p1['index'] : p2['index']])
                rejection = (inter_high - p1['price']) / p1['price']
                
                if rejection >= REJECTION_POWER:
                    steel_levels.append({
                        'price': p2['price'], 
                        'active_from_idx': p2['index'], 
                        'segment': p2['segment'],
                        'touches': 2,
                        'last_pivot_idx': p2['index'],
                        'rejection_power': rejection
                    })
                    break
    return steel_levels


def process_stock(ticker, start_dt, end_dt):
    trades = []
    try:
        with SuppressStdOut():
            ticker_obj = yf.Ticker(ticker)
            splits = ticker_obj.splits
            df = yf.download(ticker, start=start_dt, end=end_dt, interval="1d", progress=False, auto_adjust=True)
            
        if df.empty or len(df) < 50:
            return trades
        
        if isinstance(df.columns, pd.MultiIndex): 
            df.columns = df.columns.get_level_values(0)
            
        df.columns = [c.lower() for c in df.columns]
        df.index = pd.to_datetime(df.index).date

        # إنشاء وحساب شريحة التجزئة (Segments) ديناميكياً
        df["segment"] = 0
        if not splits.empty:
            split_dates = pd.to_datetime(splits.index).date
            segment = 0
            for d in split_dates:
                segment += 1
                df.loc[df.index >= d, "segment"] = segment
        
        lows, highs, closes, opens = df['low'].values, df['high'].values, df['close'].values, df['open'].values
        dates = df.index
        
        all_steel_levels = find_steel_supports_optimized(df)
        
        in_pos = False
        entry_p, entry_d, entry_day_close, entry_idx = 0, None, 0, -1
        
        # 🚨 التعديل الثاني: تهيئة مؤشر الحظر
        cooldown_until_idx = -1 

        for i in range(20, len(df)):
            if not in_pos:
                # 🚨 التعديل الثاني: التحقق من فترة الحظر قبل البحث عن صفقات
                if i < cooldown_until_idx:
                    continue

                # 🚨 التعديل الخامس: تجميع الدعوم المفعلة ومطابقة للتجزئة ولم تتجاوز MAX_SUPPORT_AGE_BARS
                available_supports = [
                    l for l in all_steel_levels
                    if l['active_from_idx'] <= i
                    and (i - l['active_from_idx']) <= MAX_SUPPORT_AGE_BARS
                    and l['segment'] == df['segment'].iloc[i]
                ]

                # 🚨 التعديل السابع: ترتيب الدعوم المتاحة بناءً على اللمسات، الحداثة، وقوة الارتداد
                available_supports = sorted(
                    available_supports,
                    key=lambda x: (
                        x.get('touches', 1), 
                        x.get('last_pivot_idx', 0), 
                        x.get('rejection_power', 0)
                    ),
                    reverse=True
                )

                # 🚨 التعديل السادس: القائمة التي تجمع أكثر من دعم صالح في نفس اليوم
                valid_matching_supports = []

                for support in available_supports:
                    lvl = support['price']
                    p2_idx = support['active_from_idx']

                    # 🚨 التعديل الرابع / الثالث: إلغاء الدعم إذا تم كسره بالإغلاق بعد تشكيله وحتى يوم الأمس (i-1)
                    if i > p2_idx + 1:
                        post_closes = closes[p2_idx + 1 : i]
                        if np.any(post_closes < lvl):
                            continue  # تجاهل الدعم لكونه كُسر سابقاً

                    upper_bound = lvl * 1.01
                    lower_bound = lvl * 0.99
                    
                    yesterday_body_low = min(opens[i-1], closes[i-1])
                    was_above = yesterday_body_low > upper_bound
                    opened_above = opens[i] >= lower_bound
                    
                    if was_above and opened_above:
                        if lows[i] <= upper_bound and lows[i] >= lower_bound:
                            # تطبيق الفلتر الصارم للابتعاد عن الدعم
                            if (closes[i] - lvl) / lvl <= MAX_ENTRY_SLIPPAGE:
                                valid_matching_supports.append(support)
                            else:
                                # 🚨 التعديل الثاني: تفعيل Cooldown الانزلاق السعري العالي
                                cooldown_until_idx = i + SLIPPAGE_COOLDOWN_DAYS

                # اختيار أفضل دعم صالح تم الوصول إليه في هذا اليوم
                if valid_matching_supports:
                    selected_support = valid_matching_supports[0]
                    entry_p = selected_support['price']
                    entry_d = dates[i]
                    entry_day_close = closes[i]
                    entry_idx = i
                    in_pos = True

            else:
                # =========================================================================
                # 🚨 التعديل الأول: تتبع الصفقة بعد يوم اللمس وحساب الأهداف/الوقف من إغلاق اليوم
                # =========================================================================
                if i == entry_idx:
                    continue

                target = entry_day_close * (1 + TARGET_PROFIT)
                stop = entry_day_close * (1 - STOP_LOSS)
                
                hit_target = highs[i] >= target
                hit_stop = lows[i] <= stop

                base_trade = {
                    'Ticker': ticker,
                    'Entry Price': round(entry_p, 3),
                    'Entry Day Close': round(entry_day_close, 3),
                    'Target Price': round(target, 3),
                    'Stop Loss': round(stop, 3),
                }

                # 1. حالة التضارب (تحقق الهدف والوقف في نفس الشمعة)
                if hit_target and hit_stop:
                    trades.append({
                        **base_trade,
                        'Status': 'Loss ❌ (Same Day Conflict)',
                        'Exit Price': round(stop, 3),
                        'Return': f"-{STOP_LOSS*100}%",
                        'Entry Date': entry_d,
                        'Exit Date': dates[i],
                        'Days Held': (dates[i] - entry_d).days
                    })
                    in_pos, cooldown_until_idx = False, i + 1

                # 2. تحقيق الهدف
                elif hit_target:
                    trades.append({
                        **base_trade,
                        'Status': 'Win ✅',
                        'Exit Price': round(target, 3),
                        'Return': f"{TARGET_PROFIT*100}%",
                        'Entry Date': entry_d,
                        'Exit Date': dates[i],
                        'Days Held': (dates[i] - entry_d).days
                    })
                    in_pos, cooldown_until_idx = False, i + 14

                # 3. ضرب وقف الخسارة
                elif hit_stop:
                    trades.append({
                        **base_trade,
                        'Status': 'Loss ❌',
                        'Exit Price': round(stop, 3),
                        'Return': f"-{STOP_LOSS*100}%",
                        'Entry Date': entry_d,
                        'Exit Date': dates[i],
                        'Days Held': (dates[i] - entry_d).days
                    })
                    in_pos, cooldown_until_idx = False, i + 1

                # 4. صفقات ما زالت مفتوحة
                elif i == len(df) - 1:
                    current_return = ((closes[i] - entry_day_close) / entry_day_close) * 100
                    trades.append({
                        **base_trade,
                        'Status': 'Open ⏳',
                        'Exit Price': round(closes[i], 3),
                        'Return': f"{current_return:.2f}% (Floating)",
                        'Entry Date': entry_d,
                        'Exit Date': dates[i],
                        'Days Held': (dates[i] - entry_d).days
                    })

    except Exception:
        pass
    return trades


def send_open_trades_to_telegram(open_trades_df):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    
    if not token or not chat_id:
        print("⚠️ متغيرات تليجرام (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID) غير مضبوطة.")
        return

    if open_trades_df.empty:
        print("📭 لا توجد صفقات مفتوحة حالياً.")
        return

    # إنشاء بصمة فريدة للصفقات المفتوحة الحالية لمنع التكرار
    current_signature = "|".join(
        sorted(f"{row['Ticker']}_{row['Entry Date']}" for _, row in open_trades_df.iterrows())
    )

    cache_file = "last_sent.txt"
    if os.path.exists(cache_file):
        with open(cache_file, "r", encoding="utf-8") as f:
            if f.read().strip() == current_signature:
                print("⏭️ نفس الصفقات المفتوحة تم إرسالها مسبقاً، تم تخطي الإرسال لمنع التكرار.")
                return

    blocks = []
    for _, row in open_trades_df.iterrows():
        entry_date_str = row['Entry Date'].strftime('%d-%m-%Y') if hasattr(row['Entry Date'], 'strftime') else str(row['Entry Date'])
        
        block = (
            f"📈 السهم: <code>{row['Ticker']}</code>\n"
            f"📅 تاريخ الدخول: {entry_date_str}\n"
            f"📩 سعر الدعم: {row['Entry Price']}\n"
            f"🔔 سعر إغلاق يوم الدخول: {row['Entry Day Close']}\n"
            f"💲 السعر الحالي: {row['Exit Price']}\n"
            f"📊 العائد العائم: {row['Return']}\n"
            f"🎯 الهدف : {row['Target Price']}\n"
            f"🛑 وقف الخسارة : {row['Stop Loss']}"
        )
        blocks.append(block)

    separator = "\n" + "=" * 18 + "\n"
    text = separator + separator.join(blocks) + separator

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        for i in range(0, len(text), 4000):
            response = requests.post(
                url,
                json={
                    "chat_id": chat_id,
                    "text": text[i:i+4000],
                    "parse_mode": "HTML"
                },
                timeout=30
            )
            if response.status_code != 200:
                print(f"❌ فشل إرسال رسالة تليجرام: {response.status_code} | {response.text}")
                return

        # تحديث ملف الكاش بعد نجاح الإرسال
        with open(cache_file, "w", encoding="utf-8") as f:
            f.write(current_signature)

        print("📨 تم إرسال تفاصيل الصفقات المفتوحة إلى تليجرام بنجاح!")
    except Exception as e:
        print(f"❌ خطأ أثناء الاتصال بتليجرام: {e}")


def run_comprehensive_backtest():
    end_date = datetime.now()
    start_date = end_date - timedelta(days=1 * 365)
    
    start_str = start_date.strftime('%Y-%m-%d')
    end_str = end_date.strftime('%Y-%m-%d')

    print(f"[{datetime.now().strftime('%H:%M:%S')}] 🚀 تشغيل المنظومة المحدثة بالتعديلات الشاملة")
    print(f"📅 فحص البيانات التاريخية لآخر سنة من: {start_str} إلى: {end_str}")
    print("─" * 60)
    
    all_results = []
    with ProcessPoolExecutor() as executor:
        futures = {executor.submit(process_stock, ticker, start_str, end_str): ticker for ticker in us_stocks}
        done = 0
        for future in as_completed(futures):
            res = future.result()
            if res:
                all_results.extend(res)
            done += 1
            if done % 40 == 0:
                print(f"🔄 تم معالجة {done}/{len(us_stocks)} سهم...")

    if all_results:
        df_res = pd.DataFrame(all_results)
        
        df_res['Sort_Order'] = df_res['Status'].apply(lambda x: 0 if x == 'Open ⏳' else 1)
        df_res = df_res.sort_values(by=['Sort_Order', 'Entry Date'], ascending=[True, False]).drop(columns=['Sort_Order'])
        
        # اسم ثابت للملف حتى يتم استبداله وتحديثه في كل تشغيل بدلاً من إنشاء ملفات متعددة
        filename = "US_Scanner_Report.xlsx"
        
        with pd.ExcelWriter(filename, engine='openpyxl') as writer:
            df_res.to_excel(writer, index=False, sheet_name='Trades Report')
            worksheet = writer.sheets['Trades Report']
            for col in worksheet.columns:
                max_length = max([len(str(cell.value)) for cell in col])
                worksheet.column_dimensions[col[0].column_letter].width = max_length + 3

        print("\n" + "═" * 50)
        print("✅ تم الفحص بنجاح طبقاً للتحديثات الجديدة!")
        print(f"📁 ملف التقرير: {filename}")
        print(f"📈 إجمالي الصفقات المكتشفة: {len(df_res)}")
        
        open_trades_df = df_res[df_res['Status'] == 'Open ⏳']
        print(f"⏳ الفرص النشطة المفتوحة حالياً: {len(open_trades_df)} سهم")
        
        closed_trades = df_res[df_res['Status'] != 'Open ⏳']
        if len(closed_trades) > 0:
            win_rate = (len(closed_trades[closed_trades['Status'] == 'Win ✅']) / len(closed_trades)) * 100
            print(f"\n🎯 نسبة نجاح الاستراتيجية: {win_rate:.2f}%")
        print("═" * 50)

        send_open_trades_to_telegram(open_trades_df)
    else:
        print("\n⚠️ لا توجد صفقات مطابقة للمحددات الصارمة خلال السنة الأخيرة.")


if __name__ == "__main__":
    run_comprehensive_backtest()


if __name__ == "__main__":
    run_comprehensive_backtest()
