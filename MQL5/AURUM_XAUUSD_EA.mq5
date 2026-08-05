//+------------------------------------------------------------------+
//|                   GoldScalperElite_v2.mq5                        |
//|          XAUUSD Aggressive Scalper - High Risk / High Reward      |
//|                                                                    |
//|  STRATEGY OVERVIEW:                                               |
//|  ─────────────────────────────────────────────────────────────── |
//|  1. TREND ENGINE   : EMA(20/50) crossover + direction filter      |
//|  2. MOMENTUM GATE  : RSI(14) oversold/overbought confirmation     |
//|  3. BREAKOUT LAYER : ATR-confirmed breakout of recent high/low    |
//|  4. SIZING ENGINE  : Equity-based risk + anti-martingale scaling  |
//|  5. TRADE MGMT     : ATR SL/TP + trailing stop + break-even      |
//|  6. FILTERS        : Session (London/NY), spread, volatility      |
//|                                                                    |
//|  ⚠ WARNING: This is a HIGH-RISK strategy. For research/testing.  |
//|  Always test thoroughly on demo before any live deployment.       |
//+------------------------------------------------------------------+
#property copyright   "GoldScalperElite v2.0"
#property link        "https://www.mql5.com"
#property version     "2.00"
#property description "Aggressive XAUUSD Scalper: EMA + RSI + ATR Breakout"
#property strict

//--- MQL5 Standard Library includes
#include <Trade\Trade.mqh>          // CTrade: order placement & modification
#include <Trade\PositionInfo.mqh>   // CPositionInfo: position introspection
#include <Trade\SymbolInfo.mqh>     // CSymbolInfo: real-time symbol data

//+------------------------------------------------------------------+
//|                      INPUT PARAMETERS                             |
//+------------------------------------------------------------------+

//──────────────────────────────────────────────────────────────────
// RISK MANAGEMENT
//──────────────────────────────────────────────────────────────────
input group              "─── ⚙ RISK MANAGEMENT ───"
input double  InpRiskPct          = 2.0;     // Base risk per trade (% of equity)
input double  InpMinLot           = 0.01;    // Minimum lot size
input double  InpMaxLot           = 5.0;     // Maximum lot size
input bool    InpAggressiveMode   = false;   // Enable anti-martingale (scale on wins)
input double  InpWinMultiplier    = 1.5;     // Lot multiplier per consecutive win
input int     InpMaxWinSteps      = 4;       // Max scaling steps (caps lot growth)
// Aggressive preset:  InpRiskPct=3.0, InpAggressiveMode=true,  InpWinMultiplier=1.5
// Balanced preset:    InpRiskPct=1.5, InpAggressiveMode=false

//──────────────────────────────────────────────────────────────────
// EMA TREND FILTER
//──────────────────────────────────────────────────────────────────
input group              "─── 📈 EMA SETTINGS ───"
input int     InpEMAFast          = 20;      // Fast EMA period
input int     InpEMASlow          = 50;      // Slow EMA period
input ENUM_MA_METHOD InpEMAMethod = MODE_EMA;// MA smoothing method

//──────────────────────────────────────────────────────────────────
// RSI MOMENTUM GATE
//──────────────────────────────────────────────────────────────────
input group              "─── 📉 RSI SETTINGS ───"
input int     InpRSIPeriod        = 14;      // RSI period
input double  InpRSIOversold      = 35.0;    // Oversold threshold (buy momentum)
input double  InpRSIOverbought    = 65.0;    // Overbought threshold (sell momentum)
input double  InpRSIMidline       = 50.0;    // RSI midline (trend confirmation)

//──────────────────────────────────────────────────────────────────
// ATR VOLATILITY ENGINE
//──────────────────────────────────────────────────────────────────
input group              "─── 🔥 ATR SETTINGS ───"
input int     InpATRPeriod        = 14;      // ATR period
input double  InpATRslMult        = 1.5;     // ATR multiplier for Stop Loss
input double  InpATRtpMult        = 2.5;     // ATR multiplier for Take Profit (RR ≈ 1.67)
input double  InpATRboMult        = 0.3;     // ATR multiplier for breakout buffer

//──────────────────────────────────────────────────────────────────
// BREAKOUT DETECTION
//──────────────────────────────────────────────────────────────────
input group              "─── 💥 BREAKOUT SETTINGS ───"
input bool    InpUseBreakout      = true;    // Enable breakout confirmation filter
input int     InpBreakoutBars     = 20;      // Lookback bars for range high/low

//──────────────────────────────────────────────────────────────────
// POSITION STACKING LIMITS
//──────────────────────────────────────────────────────────────────
input group              "─── 📊 POSITION LIMITS ───"
input int     InpMaxBuys          = 3;       // Max simultaneous BUY positions
input int     InpMaxSells         = 3;       // Max simultaneous SELL positions
input int     InpMaxTotal         = 4;       // Max total positions (all directions)

//──────────────────────────────────────────────────────────────────
// TRADE MANAGEMENT
//──────────────────────────────────────────────────────────────────
input group              "─── 🔒 TRADE MANAGEMENT ───"
input bool    InpUseBreakEven     = true;    // Enable break-even logic
input double  InpBEPips           = 20.0;    // Profit (pips) to trigger break-even
input double  InpBEBuffer         = 2.0;     // Break-even safety buffer (pips above open)
input bool    InpUseTrailing      = true;    // Enable trailing stop
input double  InpTrailStartPips   = 30.0;    // Profit (pips) before trailing begins
input double  InpTrailStepPips    = 15.0;    // Trailing step size in pips
input int     InpTimeExitMins     = 60;      // Time-based exit: close stagnant trade after X min (0=off)

//──────────────────────────────────────────────────────────────────
// SESSION FILTER (UTC/GMT times)
//──────────────────────────────────────────────────────────────────
input group              "─── 🕐 SESSION FILTER ───"
input bool    InpUseSession       = true;    // Enable London + New York session filter
input int     InpLondonOpen       = 7;       // London session open  (UTC hour)
input int     InpLondonClose      = 16;      // London session close (UTC hour)
input int     InpNYOpen           = 13;      // New York session open  (UTC hour)
input int     InpNYClose          = 21;      // New York session close (UTC hour)

//──────────────────────────────────────────────────────────────────
// SPREAD FILTER
//──────────────────────────────────────────────────────────────────
input group              "─── 📡 SPREAD FILTER ───"
input bool    InpUseSpread        = true;    // Enable spread filter
input long    InpMaxSpread        = 50;      // Maximum allowed spread in broker points

//──────────────────────────────────────────────────────────────────
// EA IDENTITY & LOGGING
//──────────────────────────────────────────────────────────────────
input group              "─── 🔑 EA SETTINGS ───"
input long    InpMagic            = 202501;  // Magic number (unique EA identifier)
input bool    InpVerbose          = true;    // Enable detailed journal logging
input bool    InpNewsFilter       = false;   // News filter placeholder (extend here)

//+------------------------------------------------------------------+
//|               GLOBAL OBJECTS & STATE VARIABLES                   |
//+------------------------------------------------------------------+

//--- Trade library objects
CTrade         g_trade;       // Order execution engine
CPositionInfo  g_pos;         // Position property reader
CSymbolInfo    g_sym;         // Live symbol data provider

//--- Indicator handles (created in OnInit, released in OnDeinit)
int  g_hEMAFast  = INVALID_HANDLE;
int  g_hEMASlow  = INVALID_HANDLE;
int  g_hRSI      = INVALID_HANDLE;
int  g_hATR      = INVALID_HANDLE;

//--- Indicator value arrays (ArraySetAsSeries=true → index 0 = latest bar)
double g_EMAFast[];
double g_EMASlow[];
double g_RSI[];
double g_ATR[];

//--- New-bar gate: prevents multiple signal evaluations per candle
datetime g_lastBar = 0;

//--- Last known ATR for use in position management (updated on every new bar)
double g_lastATR  = 0.0;

//--- Performance & statistics (informational; does NOT restrict trading)
int    g_consecWins   = 0;     // Consecutive winning trades (anti-martingale input)
int    g_consecLosses = 0;     // Consecutive losing trades
double g_peakEquity   = 0.0;   // Equity high-water mark for drawdown calc
double g_maxDD        = 0.0;   // Maximum observed drawdown percentage
int    g_totalTrades  = 0;     // Total trades opened this session
int    g_wins         = 0;     // Total winning closed trades
int    g_losses       = 0;     // Total losing closed trades
double g_startBal     = 0.0;   // Balance at EA startup

//--- Deal deduplication: prevent OnTrade() from counting same deal twice
ulong  g_lastDealProcessed = 0;

//--- Symbol precision
double g_point;         // Smallest price movement (e.g., 0.01 for XAUUSD 2-digit)
int    g_digits;        // Decimal places (2 for most XAUUSD brokers)
double g_pipVal;        // 1 pip in price units (10 × point for XAUUSD)

//--- EA metadata
const string EA_NAME  = "GoldScalperElite v2.0";

//+------------------------------------------------------------------+
//|                          OnInit()                                |
//|  Called once when EA is attached to chart or MT5 starts.         |
//|  Sets up all indicators, validates parameters, initialises state.|
//+------------------------------------------------------------------+
int OnInit()
{
   //─── 1. SYMBOL VALIDATION ─────────────────────────────────────
   // EA is built and optimised exclusively for XAUUSD (Gold).
   string sym = _Symbol;
   StringToUpper(sym);
   if(StringFind(sym, "XAUUSD") < 0 && StringFind(sym, "GOLD") < 0)
   {
      Alert(EA_NAME + ": Must be attached to XAUUSD! Detected: " + _Symbol);
      Print(EA_NAME, ": INIT FAILED - Wrong symbol.");
      return INIT_FAILED;
   }

   //─── 2. SYMBOL INFO SETUP ─────────────────────────────────────
   if(!g_sym.Name(_Symbol))
   {
      Print(EA_NAME, ": Failed to initialise CSymbolInfo.");
      return INIT_FAILED;
   }
   g_sym.RefreshRates();

   g_digits = (int)g_sym.Digits();
   g_point  = g_sym.Point();

   // XAUUSD pip convention: 1 pip = 10 × point regardless of digit count
   // (2 digits: point=0.01, pip=0.10 | 3 digits: point=0.001, pip=0.010)
   g_pipVal = g_point * 10.0;

   //─── 3. PARAMETER VALIDATION ──────────────────────────────────
   if(InpEMAFast >= InpEMASlow)
   {
      Print(EA_NAME, ": WARNING - Fast EMA (", InpEMAFast, 
            ") >= Slow EMA (", InpEMASlow, "). Logic will be inverted.");
   }
   if(InpRSIOversold >= InpRSIOverbought)
   {
      Print(EA_NAME, ": ERROR - RSI oversold must be < overbought.");
      return INIT_FAILED;
   }
   if(InpATRslMult <= 0.0 || InpATRtpMult <= 0.0)
   {
      Print(EA_NAME, ": ERROR - ATR multipliers must be positive.");
      return INIT_FAILED;
   }
   if(InpRiskPct <= 0.0 || InpRiskPct > 100.0)
   {
      Print(EA_NAME, ": ERROR - Risk % must be 0–100.");
      return INIT_FAILED;
   }

   //─── 4. CTRADE CONFIGURATION ──────────────────────────────────
   g_trade.SetExpertMagicNumber(InpMagic);
   g_trade.SetDeviationInPoints(30);     // Max 3-pip slippage tolerance
   g_trade.SetAsyncMode(false);          // Synchronous mode: wait for server reply

   // Auto-detect broker's supported filling mode
   // SYMBOL_FILLING_MODE bitmask: bit0 = FOK supported, bit1 = IOC supported
   long fillMask = SymbolInfoInteger(_Symbol, SYMBOL_FILLING_MODE);
   if(fillMask == 0)
      g_trade.SetTypeFilling(ORDER_FILLING_RETURN);
   else if((fillMask & 1) != 0)
      g_trade.SetTypeFilling(ORDER_FILLING_FOK);
   else
      g_trade.SetTypeFilling(ORDER_FILLING_IOC);

   //─── 5. INDICATOR HANDLE CREATION ─────────────────────────────
   g_hEMAFast = iMA(_Symbol, _Period, InpEMAFast, 0, InpEMAMethod, PRICE_CLOSE);
   g_hEMASlow = iMA(_Symbol, _Period, InpEMASlow, 0, InpEMAMethod, PRICE_CLOSE);
   g_hRSI     = iRSI(_Symbol, _Period, InpRSIPeriod, PRICE_CLOSE);
   g_hATR     = iATR(_Symbol, _Period, InpATRPeriod);

   if(g_hEMAFast == INVALID_HANDLE || g_hEMASlow == INVALID_HANDLE ||
      g_hRSI     == INVALID_HANDLE || g_hATR     == INVALID_HANDLE)
   {
      Print(EA_NAME, ": CRITICAL - Indicator handle creation failed.");
      ReleaseIndicators();
      return INIT_FAILED;
   }

   //─── 6. ARRAY SERIES ORIENTATION ─────────────────────────────
   // index[0] = most recent (forming) bar
   // index[1] = last closed bar  ← used for signal evaluation
   // index[2] = bar before that  ← used for crossover comparison
   ArraySetAsSeries(g_EMAFast, true);
   ArraySetAsSeries(g_EMASlow, true);
   ArraySetAsSeries(g_RSI,     true);
   ArraySetAsSeries(g_ATR,     true);

   //─── 7. PERFORMANCE BASELINE ─────────────────────────────────
   g_startBal   = AccountInfoDouble(ACCOUNT_BALANCE);
   g_peakEquity = AccountInfoDouble(ACCOUNT_EQUITY);

   //─── 8. STARTUP LOG ──────────────────────────────────────────
   if(InpVerbose)
   {
      Print("═══════════════════════════════════════════════");
      Print(EA_NAME, " — INITIALIZED SUCCESSFULLY");
      Print("Symbol     : ", _Symbol, "  TF: ", EnumToString(_Period));
      Print("Balance    : $", DoubleToString(g_startBal, 2));
      Print("Risk/Trade : ", InpRiskPct, "%  Mode: ", 
            InpAggressiveMode ? "AGGRESSIVE (anti-martingale ON)" : "BALANCED");
      Print("EMA        : Fast=", InpEMAFast, "  Slow=", InpEMASlow);
      Print("RSI        : Period=", InpRSIPeriod, "  OB/OS=", 
            InpRSIOverbought, "/", InpRSIOversold);
      Print("ATR        : Period=", InpATRPeriod, 
            "  SL×", InpATRslMult, "  TP×", InpATRtpMult);
      Print("Max Pos    : Buy=", InpMaxBuys, "  Sell=", InpMaxSells, 
            "  Total=", InpMaxTotal);
      Print("Breakout   : ", InpUseBreakout ? "ON" : "OFF", 
            "  Lookback=", InpBreakoutBars, " bars");
      Print("Session    : ", InpUseSession ? "ON" : "OFF");
      Print("Spread     : ", InpUseSpread ? "ON  Max=" + IntegerToString(InpMaxSpread) + " pts" : "OFF");
      Print("Digits     : ", g_digits, "  Point=", g_point, "  PipVal=", g_pipVal);
      Print("Magic      : ", InpMagic);
      Print("═══════════════════════════════════════════════");
   }

   RefreshComment();
   return INIT_SUCCEEDED;
}

//+------------------------------------------------------------------+
//|                         OnDeinit()                               |
//|  Called when EA is removed, chart closed, or terminal shuts.     |
//+------------------------------------------------------------------+
void OnDeinit(const int reason)
{
   ReleaseIndicators();
   Comment("");  // Clear chart overlay

   if(InpVerbose)
   {
      Print("═══════════════════════════════════════════════");
      Print(EA_NAME, " — STOPPED | Reason code: ", reason);
      Print("Final Balance : $", DoubleToString(AccountInfoDouble(ACCOUNT_BALANCE), 2));
      Print("Trades opened : ", g_totalTrades);
      Print("Wins/Losses   : ", g_wins, "/", g_losses);
      if(g_wins + g_losses > 0)
         Print("Win Rate      : ", 
               DoubleToString(100.0 * g_wins / (g_wins + g_losses), 1), "%");
      Print("Max Drawdown  : ", DoubleToString(g_maxDD, 2), "%");
      Print("═══════════════════════════════════════════════");
   }
}

//+------------------------------------------------------------------+
//|                          OnTick()                                |
//|  The main event handler — fired on every new price quote.        |
//|                                                                   |
//|  Flow:                                                            |
//|  1. Refresh symbol data & update drawdown tracker                |
//|  2. Manage existing positions (trail/BE/time exit) — every tick  |
//|  3. Gate on new bar — entry logic runs once per candle open      |
//|  4. Load indicators (confirmed bars only)                        |
//|  5. Apply filters (session, spread)                              |
//|  6. Generate composite signal                                    |
//|  7. Calculate dynamic lot size                                   |
//|  8. Execute trade with ATR-based SL/TP                           |
//+------------------------------------------------------------------+
void OnTick()
{
   //─── Refresh live price data ──────────────────────────────────
   g_sym.RefreshRates();

   //─── Track drawdown (informational; does NOT halt trading) ────
   TrackDrawdown();

   //─── Position management runs on EVERY tick ───────────────────
   // (trailing stop and break-even must react to live price, not just bar opens)
   ManagePositions();

   //─── NEW BAR GATE: entry logic only on candle open ───────────
   if(!IsNewBar()) return;

   //─── Load all 4 indicator values (bars 0–3) ──────────────────
   if(!LoadIndicators()) return;

   //─── Update cached ATR for use in ManagePositions() ──────────
   if(g_ATR[1] > 0.0) g_lastATR = g_ATR[1];

   //─── FILTER: Session (London 07-16 + New York 13-21 UTC) ─────
   if(InpUseSession && !InSession())
   {
      if(InpVerbose) Print(EA_NAME, ": [FILTER] Outside trading sessions.");
      return;
   }

   //─── FILTER: Spread ──────────────────────────────────────────
   if(InpUseSpread && !SpreadOK())
   {
      if(InpVerbose)
         Print(EA_NAME, ": [FILTER] High spread=", 
               SymbolInfoInteger(_Symbol, SYMBOL_SPREAD), " pts (max=", InpMaxSpread, ")");
      return;
   }

   //─── FILTER: News placeholder ─────────────────────────────────
   // Extend this block with an economic calendar API or custom feed
   if(InpNewsFilter)
   {
      // TODO: integrate calendar feed here. Example:
      //   if(IsHighImpactNewsNow()) return;
   }

   //─── POSITION COUNT CHECK ─────────────────────────────────────
   int buyCnt   = CountPos(POSITION_TYPE_BUY);
   int sellCnt  = CountPos(POSITION_TYPE_SELL);
   int totalCnt = buyCnt + sellCnt;

   if(totalCnt >= InpMaxTotal)
   {
      if(InpVerbose)
         Print(EA_NAME, ": [LIMIT] Max total positions (", 
               totalCnt, "/", InpMaxTotal, "). Skipping.");
      return;
   }

   //─── SIGNAL GENERATION ───────────────────────────────────────
   int signal = GetSignal(buyCnt, sellCnt);
   if(signal == 0) return;

   //─── DIRECTIONAL STACK LIMITS ─────────────────────────────────
   if(signal ==  1 && buyCnt  >= InpMaxBuys)  return;
   if(signal == -1 && sellCnt >= InpMaxSells) return;

   //─── DYNAMIC LOT SIZING ──────────────────────────────────────
   double lots = CalcLotSize();
   if(lots <= 0.0)
   {
      Print(EA_NAME, ": Lot size returned 0. Skipping entry.");
      return;
   }

   //─── ATR-BASED SL / TP ───────────────────────────────────────
   double atr  = g_ATR[1];
   double slD  = NormalizeDouble(atr * InpATRslMult, g_digits);
   double tpD  = NormalizeDouble(atr * InpATRtpMult, g_digits);

   // Ensure SL/TP respect broker's minimum stop distance
   double minStop = (double)SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * g_point;
   if(slD < minStop + g_point) slD = minStop + g_point;
   if(tpD < minStop + g_point) tpD = minStop + g_point;

   double ask = g_sym.Ask();
   double bid = g_sym.Bid();

   //─── EXECUTE BUY ─────────────────────────────────────────────
   if(signal == 1)
   {
      double sl = NormalizeDouble(ask - slD, g_digits);
      double tp = NormalizeDouble(ask + tpD, g_digits);

      if(InpVerbose)
         Print(EA_NAME, ": >> BUY | Lots=", lots,
               "  Ask=", ask, "  SL=", sl, "  TP=", tp,
               "  ATR=", DoubleToString(atr, g_digits),
               "  RSI=", DoubleToString(g_RSI[1], 1),
               "  WinStreak=", g_consecWins);

      if(g_trade.Buy(lots, _Symbol, ask, sl, tp, EA_NAME))
      {
         g_totalTrades++;
         if(InpVerbose)
            Print(EA_NAME, ": BUY confirmed | Ticket=", g_trade.ResultOrder(),
                  "  ExecPrice=", g_trade.ResultPrice());
      }
      else
      {
         Print(EA_NAME, ": BUY FAILED | Code=", g_trade.ResultRetcode(),
               " → ", g_trade.ResultRetcodeDescription());
      }
   }
   //─── EXECUTE SELL ────────────────────────────────────────────
   else if(signal == -1)
   {
      double sl = NormalizeDouble(bid + slD, g_digits);
      double tp = NormalizeDouble(bid - tpD, g_digits);

      if(InpVerbose)
         Print(EA_NAME, ": >> SELL | Lots=", lots,
               "  Bid=", bid, "  SL=", sl, "  TP=", tp,
               "  ATR=", DoubleToString(atr, g_digits),
               "  RSI=", DoubleToString(g_RSI[1], 1),
               "  WinStreak=", g_consecWins);

      if(g_trade.Sell(lots, _Symbol, bid, sl, tp, EA_NAME))
      {
         g_totalTrades++;
         if(InpVerbose)
            Print(EA_NAME, ": SELL confirmed | Ticket=", g_trade.ResultOrder(),
                  "  ExecPrice=", g_trade.ResultPrice());
      }
      else
      {
         Print(EA_NAME, ": SELL FAILED | Code=", g_trade.ResultRetcode(),
               " → ", g_trade.ResultRetcodeDescription());
      }
   }

   RefreshComment();
}

//+------------------------------------------------------------------+
//|                         OnTrade()                                |
//|  Fired by MT5 whenever the trade environment changes.            |
//|  Used to update consecutive win/loss counters for lot scaling.   |
//+------------------------------------------------------------------+
void OnTrade()
{
   ScanRecentDeals();
   RefreshComment();
}

//+------------------------------------------------------------------+
//|                      LoadIndicators()                            |
//|  Copies the last 4 bars of data from each indicator buffer.      |
//|  Uses confirmed bars [1],[2],[3] for signal; [0] is forming.     |
//+------------------------------------------------------------------+
bool LoadIndicators()
{
   if(CopyBuffer(g_hEMAFast, 0, 0, 4, g_EMAFast) < 4)
   { Print(EA_NAME, ": CopyBuffer EMAFast failed"); return false; }

   if(CopyBuffer(g_hEMASlow, 0, 0, 4, g_EMASlow) < 4)
   { Print(EA_NAME, ": CopyBuffer EMASlow failed"); return false; }

   if(CopyBuffer(g_hRSI,     0, 0, 4, g_RSI)     < 4)
   { Print(EA_NAME, ": CopyBuffer RSI failed");    return false; }

   if(CopyBuffer(g_hATR,     0, 0, 4, g_ATR)     < 4)
   { Print(EA_NAME, ": CopyBuffer ATR failed");    return false; }

   return true;
}

//+------------------------------------------------------------------+
//|                       GetSignal()                                |
//|  Composite signal generator: EMA trend × RSI momentum × breakout |
//|                                                                   |
//|  Returns: +1 = Buy, -1 = Sell, 0 = No trade                     |
//|                                                                   |
//|  Logic layers:                                                    |
//|  [A] EMA trend filter      — primary direction bias              |
//|  [B] EMA crossover check   — fresh entry trigger                  |
//|  [C] RSI momentum gate     — avoids fading momentum entries      |
//|  [D] ATR volatility floor  — skips low-volatility, choppy bars   |
//|  [E] Breakout confirmation — price must break range high/low     |
//|  [F] Stack guard           — tighter rule when already in trades  |
//+------------------------------------------------------------------+
int GetSignal(int buyCount, int sellCount)
{
   //─── Use completed bars [1] and [2] only ─────────────────────
   double emaF1  = g_EMAFast[1];   // Fast EMA, last closed bar
   double emaF2  = g_EMAFast[2];   // Fast EMA, bar before that
   double emaS1  = g_EMASlow[1];   // Slow EMA, last closed bar
   double emaS2  = g_EMASlow[2];   // Slow EMA, bar before that
   double rsi1   = g_RSI[1];       // RSI, last closed bar
   double rsi2   = g_RSI[2];       // RSI, bar before that
   double atr1   = g_ATR[1];       // ATR, last closed bar

   //─── [A] EMA TREND DIRECTION ─────────────────────────────────
   bool trendBull = (emaF1 > emaS1);   // Fast EMA above slow → uptrend
   bool trendBear = (emaF1 < emaS1);   // Fast EMA below slow → downtrend

   //─── [B] EMA CROSSOVER DETECTION ─────────────────────────────
   // A "fresh" crossover is the strongest entry signal
   bool crossBull = (emaF2 <= emaS2) && (emaF1 > emaS1);  // Bullish cross
   bool crossBear = (emaF2 >= emaS2) && (emaF1 < emaS1);  // Bearish cross

   //─── [C] RSI MOMENTUM ANALYSIS ───────────────────────────────
   // Buy momentum:  RSI rebounded from oversold territory, or is in bullish zone
   bool rsiBounceBull   = (rsi2 < InpRSIOversold)    && (rsi1 >= InpRSIOversold);
   bool rsiBullZone     = (rsi1 > InpRSIMidline)     && (rsi1 < InpRSIOverbought);
   bool rsiMomBull      = rsiBounceBull || rsiBullZone;

   // Sell momentum: RSI retreated from overbought territory, or is in bearish zone
   bool rsiDropBear     = (rsi2 > InpRSIOverbought)  && (rsi1 <= InpRSIOverbought);
   bool rsiBearZone     = (rsi1 < InpRSIMidline)     && (rsi1 > InpRSIOversold);
   bool rsiMomBear      = rsiDropBear || rsiBearZone;

   //─── [D] ATR VOLATILITY FLOOR ────────────────────────────────
   // Skip entries when price is moving too slowly (choppy low-ATR conditions).
   // Minimum: ATR must be at least 3 pips worth of movement.
   double volFloor = g_pipVal * 3.0;
   if(atr1 < volFloor)
   {
      if(InpVerbose)
         Print(EA_NAME, ": [SIGNAL] Low volatility floor. ATR=",
               DoubleToString(atr1, g_digits), " < min=", DoubleToString(volFloor, g_digits));
      return 0;
   }

   //─── [E] BREAKOUT CONFIRMATION ───────────────────────────────
   bool boLong = true, boShort = true;
   if(InpUseBreakout)
   {
      boLong  = BreakoutDetect(1);    // Price broke above recent range high
      boShort = BreakoutDetect(-1);   // Price broke below recent range low
   }

   //─── [F] STACKING GUARD ──────────────────────────────────────
   // When already holding positions in a direction, require a fresh crossover
   // before adding another — avoids pyramiding into overextended moves.
   bool stackBull  = (buyCount  == 0) || crossBull;
   bool stackBear  = (sellCount == 0) || crossBear;

   //─── COMPOSITE SIGNAL EVALUATION ─────────────────────────────
   bool buySignal  = trendBull && rsiMomBull  && boLong  && stackBull;
   bool sellSignal = trendBear && rsiMomBear  && boShort && stackBear;

   //─── Debug log when a signal forms ───────────────────────────
   if(InpVerbose && (buySignal || sellSignal))
      Print(EA_NAME, ": [SIGNAL] EMAf=", DoubleToString(emaF1, g_digits),
            " EMAs=", DoubleToString(emaS1, g_digits),
            " | RSI=", DoubleToString(rsi1, 1),
            " | ATR=", DoubleToString(atr1, g_digits),
            " | BUY=", buySignal, " SELL=", sellSignal);

   //─── Return signal (reject if both fire simultaneously) ──────
   if(buySignal && sellSignal) return 0;  // Conflict → skip
   if(buySignal)               return  1;
   if(sellSignal)              return -1;
   return 0;
}

//+------------------------------------------------------------------+
//|                     BreakoutDetect()                             |
//|  Returns true if the last completed bar broke out of the recent   |
//|  price range, confirmed by an ATR buffer.                        |
//|                                                                   |
//|  direction: +1 = bullish breakout (close > range high + ATR buf) |
//|             -1 = bearish breakout (close < range low  - ATR buf) |
//+------------------------------------------------------------------+
bool BreakoutDetect(int direction)
{
   MqlRates rates[];
   ArraySetAsSeries(rates, true);

   // Need: bar[0] (forming) + bar[1] (trigger) + InpBreakoutBars (range)
   int needed = InpBreakoutBars + 3;
   if(CopyRates(_Symbol, _Period, 0, needed, rates) < needed)
   {
      if(InpVerbose) Print(EA_NAME, ": BreakoutDetect - insufficient rate data");
      return false;
   }

   //─── Build range from bars [2 .. InpBreakoutBars+1] ──────────
   // Exclude bar[0] (forming) and bar[1] (the bar we're testing)
   double rHigh = -DBL_MAX;
   double rLow  =  DBL_MAX;
   for(int i = 2; i < InpBreakoutBars + 2; i++)
   {
      if(rates[i].high > rHigh) rHigh = rates[i].high;
      if(rates[i].low  < rLow)  rLow  = rates[i].low;
   }

   //─── ATR confirmation buffer prevents false breakout spikes ──
   double atrBuf = g_ATR[1] * InpATRboMult;

   //─── Test the last completed bar [1] ──────────────────────────
   double closeLast = rates[1].close;

   if(direction ==  1) return (closeLast > rHigh + atrBuf);  // Bullish breakout
   if(direction == -1) return (closeLast < rLow  - atrBuf);  // Bearish breakout

   return false;
}

//+------------------------------------------------------------------+
//|                       CalcLotSize()                              |
//|  Equity-based position sizing with optional anti-martingale.     |
//|                                                                   |
//|  Formula: Lot = (Equity × Risk%) / (SL_distance_in_ticks × TV)  |
//|  Anti-martingale: Lot scales up by InpWinMultiplier per consec   |
//|  win, capped at InpMaxWinSteps scaling steps.                    |
//+------------------------------------------------------------------+
double CalcLotSize()
{
   double equity   = AccountInfoDouble(ACCOUNT_EQUITY);
   double balance  = AccountInfoDouble(ACCOUNT_BALANCE);
   double baseRef  = MathMin(equity, balance);  // Cautious: use lesser value

   //─── Base risk amount ─────────────────────────────────────────
   double riskAmt  = baseRef * (InpRiskPct / 100.0);

   //─── Anti-martingale multiplier ──────────────────────────────
   double scaleMul = 1.0;
   if(InpAggressiveMode && g_consecWins > 0)
   {
      int steps   = MathMin(g_consecWins, InpMaxWinSteps);
      scaleMul    = MathPow(InpWinMultiplier, steps);
      if(InpVerbose)
         Print(EA_NAME, ": [SIZING] Anti-martingale | Streak=", g_consecWins,
               "  Steps=", steps, "  Multiplier=", DoubleToString(scaleMul, 3));
   }
   riskAmt *= scaleMul;

   //─── SL distance from ATR ─────────────────────────────────────
   double atr = g_ATR[1];
   if(atr <= 0.0)
   {
      Print(EA_NAME, ": CalcLotSize - ATR is 0. Falling back to min lot.");
      return InpMinLot;
   }
   double slDist = atr * InpATRslMult;

   //─── Convert SL distance to monetary risk per lot ─────────────
   // Risk per lot = (SL_distance / tick_size) × tick_value
   double tickVal = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double tickSz  = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);

   if(tickSz <= 0.0 || tickVal <= 0.0)
   {
      Print(EA_NAME, ": CalcLotSize - Invalid tick info. Using min lot.");
      return InpMinLot;
   }

   double slTicks  = slDist / tickSz;
   double riskPerLot = slTicks * tickVal;

   if(riskPerLot <= 0.0)
   {
      Print(EA_NAME, ": CalcLotSize - riskPerLot=0. Using min lot.");
      return InpMinLot;
   }

   double rawLot = riskAmt / riskPerLot;

   //─── Normalise to broker's lot step and clamp to limits ──────
   double lotStep = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double minLot  = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double maxLot  = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   if(lotStep <= 0.0) lotStep = 0.01;

   rawLot = MathFloor(rawLot / lotStep) * lotStep;                    // Round down to step
   rawLot = MathMax(rawLot, MathMax(InpMinLot, minLot));             // Apply minimums
   rawLot = MathMin(rawLot, MathMin(InpMaxLot, maxLot));             // Apply maximums

   return NormalizeDouble(rawLot, 2);
}

//+------------------------------------------------------------------+
//|                    ManagePositions()                             |
//|  Called on every tick to manage open positions:                  |
//|  1. Break-even: moves SL to open price after X pips profit       |
//|  2. Trailing stop: locks in profit as price advances             |
//|  3. Time-based exit: closes stagnant trades after X minutes      |
//+------------------------------------------------------------------+
void ManagePositions()
{
   // Use cached ATR (updated on bar open) as reference for time exit
   double atrRef = (g_lastATR > 0.0) ? g_lastATR : (g_pipVal * 10.0);

   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(!PositionSelectByTicket(ticket)) continue;

      //─── Filter: only this EA's positions on this symbol ──────
      if(PositionGetString(POSITION_SYMBOL)  != _Symbol)   continue;
      if(PositionGetInteger(POSITION_MAGIC)  != InpMagic)  continue;

      //─── Extract position data ────────────────────────────────
      ENUM_POSITION_TYPE posType  = (ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE);
      double openPx   = PositionGetDouble(POSITION_PRICE_OPEN);
      double curSL    = PositionGetDouble(POSITION_SL);
      double curTP    = PositionGetDouble(POSITION_TP);
      datetime openDt = (datetime)PositionGetInteger(POSITION_TIME);

      // Current market price relative to position direction
      double curPx    = (posType == POSITION_TYPE_BUY) ? g_sym.Bid() : g_sym.Ask();

      //─── Break-Even ───────────────────────────────────────────
      if(InpUseBreakEven)
         ApplyBreakEven(ticket, posType, openPx, curSL, curTP, curPx);

      //─── Trailing Stop ────────────────────────────────────────
      if(InpUseTrailing)
         ApplyTrailingStop(ticket, posType, openPx, curSL, curTP, curPx);

      //─── Time-Based Exit ──────────────────────────────────────
      if(InpTimeExitMins > 0)
      {
         int minsOpen = (int)((TimeCurrent() - openDt) / 60);

         if(minsOpen >= InpTimeExitMins)
         {
            // Only close if price hasn't moved ≥ 0.5 ATR (trade is stagnant)
            double delta = MathAbs(curPx - openPx);
            if(delta < atrRef * 0.5)
            {
               if(InpVerbose)
                  Print(EA_NAME, ": [TIME EXIT] Ticket=", ticket,
                        "  Open=", minsOpen, "min"
                        "  Δ=", DoubleToString(delta, g_digits),
                        "  (threshold=", DoubleToString(atrRef * 0.5, g_digits), ")");
               g_trade.PositionClose(ticket);
            }
         }
      }
   }
}

//+------------------------------------------------------------------+
//|                      ApplyBreakEven()                            |
//|  Moves SL to open price (+ small buffer) once price has moved    |
//|  InpBEPips in profit. Protects the trade from turning into a loss.|
//+------------------------------------------------------------------+
void ApplyBreakEven(ulong ticket, ENUM_POSITION_TYPE type,
                    double openPx, double curSL, double curTP, double curPx)
{
   double beDist  = InpBEPips   * g_pipVal;   // Distance to trigger BE
   double beBuf   = InpBEBuffer * g_pipVal;   // Buffer above/below open price

   double newSL   = 0.0;
   bool   doMod   = false;

   if(type == POSITION_TYPE_BUY)
   {
      // Trigger when price has gained beDist pips
      if(curPx >= openPx + beDist)
      {
         newSL = NormalizeDouble(openPx + beBuf, g_digits);
         // Only modify if the new SL is an improvement
         if(newSL > curSL + g_point) doMod = true;
      }
   }
   else // SELL
   {
      if(curPx <= openPx - beDist)
      {
         newSL = NormalizeDouble(openPx - beBuf, g_digits);
         // Only modify if the new SL is lower (tighter for seller)
         if(curSL == 0.0 || newSL < curSL - g_point) doMod = true;
      }
   }

   if(!doMod) return;

   if(g_trade.PositionModify(ticket, newSL, curTP))
   {
      if(InpVerbose)
         Print(EA_NAME, ": [BE SET] Ticket=", ticket, "  NewSL=", newSL);
   }
   else
   {
      if(InpVerbose)
         Print(EA_NAME, ": [BE FAIL] Ticket=", ticket,
               "  Code=", g_trade.ResultRetcode());
   }
}

//+------------------------------------------------------------------+
//|                    ApplyTrailingStop()                           |
//|  Trails the SL behind price by InpTrailStepPips once price has   |
//|  moved InpTrailStartPips in profit. Locks in progressive gains.  |
//+------------------------------------------------------------------+
void ApplyTrailingStop(ulong ticket, ENUM_POSITION_TYPE type,
                       double openPx, double curSL, double curTP, double curPx)
{
   double tStart  = InpTrailStartPips * g_pipVal;  // Profit before trailing begins
   double tStep   = InpTrailStepPips  * g_pipVal;  // SL trails price by this amount

   double newSL   = 0.0;
   bool   doMod   = false;

   if(type == POSITION_TYPE_BUY)
   {
      if(curPx >= openPx + tStart)
      {
         newSL = NormalizeDouble(curPx - tStep, g_digits);
         if(newSL > curSL + g_point) doMod = true;
      }
   }
   else // SELL
   {
      if(curPx <= openPx - tStart)
      {
         newSL = NormalizeDouble(curPx + tStep, g_digits);
         if(curSL == 0.0 || newSL < curSL - g_point) doMod = true;
      }
   }

   if(!doMod) return;

   if(g_trade.PositionModify(ticket, newSL, curTP))
   {
      if(InpVerbose)
         Print(EA_NAME, ": [TRAIL] Ticket=", ticket, "  NewSL=", newSL);
   }
   else
   {
      if(InpVerbose)
         Print(EA_NAME, ": [TRAIL FAIL] Ticket=", ticket,
               "  Code=", g_trade.ResultRetcode());
   }
}

//+------------------------------------------------------------------+
//|                       CountPos()                                 |
//|  Returns the number of open positions of given type for this EA. |
//+------------------------------------------------------------------+
int CountPos(ENUM_POSITION_TYPE posType)
{
   int cnt = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong t = PositionGetTicket(i);
      if(t == 0) continue;
      if(!PositionSelectByTicket(t)) continue;
      if(PositionGetString(POSITION_SYMBOL)  != _Symbol)   continue;
      if(PositionGetInteger(POSITION_MAGIC)  != InpMagic)  continue;
      if((ENUM_POSITION_TYPE)PositionGetInteger(POSITION_TYPE) == posType)
         cnt++;
   }
   return cnt;
}

//+------------------------------------------------------------------+
//|                        IsNewBar()                                |
//|  Returns true exactly once per new bar open (edge-triggered).    |
//+------------------------------------------------------------------+
bool IsNewBar()
{
   datetime barTime = iTime(_Symbol, _Period, 0);
   if(barTime != g_lastBar)
   {
      g_lastBar = barTime;
      return true;
   }
   return false;
}

//+------------------------------------------------------------------+
//|                         InSession()                              |
//|  Returns true when current GMT time is within active sessions.   |
//|  London: InpLondonOpen–InpLondonClose (default 07:00–16:00 UTC)  |
//|  New York: InpNYOpen–InpNYClose     (default 13:00–21:00 UTC)    |
//|  Weekend trading is blocked regardless.                           |
//+------------------------------------------------------------------+
bool InSession()
{
   MqlDateTime t;
   TimeToStruct(TimeGMT(), t);

   // Block weekends: no XAUUSD trading Sat/Sun
   if(t.day_of_week == SATURDAY || t.day_of_week == SUNDAY)
      return false;

   int h = t.hour;
   bool london = (h >= InpLondonOpen && h < InpLondonClose);
   bool ny     = (h >= InpNYOpen     && h < InpNYClose);

   return (london || ny);
}

//+------------------------------------------------------------------+
//|                         SpreadOK()                               |
//|  Returns true when the current spread is within user-defined max.|
//+------------------------------------------------------------------+
bool SpreadOK()
{
   return (SymbolInfoInteger(_Symbol, SYMBOL_SPREAD) <= InpMaxSpread);
}

//+------------------------------------------------------------------+
//|                      TrackDrawdown()                             |
//|  Tracks equity peak and computes current/max drawdown.           |
//|  Informational only — does NOT restrict trading activity.        |
//+------------------------------------------------------------------+
void TrackDrawdown()
{
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);

   if(equity > g_peakEquity) g_peakEquity = equity;

   if(g_peakEquity > 0.0)
   {
      double dd = ((g_peakEquity - equity) / g_peakEquity) * 100.0;
      if(dd > g_maxDD) g_maxDD = dd;
   }
}

//+------------------------------------------------------------------+
//|                    ScanRecentDeals()                             |
//|  Called from OnTrade(). Finds the most recently closed deal      |
//|  from this EA and updates the consecutive win/loss counters.     |
//|  Uses g_lastDealProcessed to prevent double-counting.            |
//+------------------------------------------------------------------+
void ScanRecentDeals()
{
   // Search history of the last 7 days for closed deals
   if(!HistorySelect(TimeCurrent() - 604800, TimeCurrent())) return;

   int total = HistoryDealsTotal();
   if(total == 0) return;

   // Iterate from newest deal backwards
   for(int i = total - 1; i >= 0; i--)
   {
      ulong dTicket = HistoryDealGetTicket(i);
      if(dTicket == 0) continue;

      // Skip if already processed (prevents double-counting on multi-OnTrade calls)
      if(dTicket == g_lastDealProcessed) break;

      // Filter: only this EA's deals on this symbol
      if(HistoryDealGetInteger(dTicket, DEAL_MAGIC)  != InpMagic) continue;
      if(HistoryDealGetString(dTicket,  DEAL_SYMBOL) != _Symbol)  continue;

      // Only evaluate position-closing deals (DEAL_ENTRY_OUT = regular close)
      ENUM_DEAL_ENTRY entry = (ENUM_DEAL_ENTRY)HistoryDealGetInteger(dTicket, DEAL_ENTRY);
      if(entry != DEAL_ENTRY_OUT && entry != DEAL_ENTRY_INOUT) continue;

      // Net P&L including swap and commission
      double profit = HistoryDealGetDouble(dTicket, DEAL_PROFIT)
                    + HistoryDealGetDouble(dTicket, DEAL_SWAP)
                    + HistoryDealGetDouble(dTicket, DEAL_COMMISSION);

      g_lastDealProcessed = dTicket;  // Mark as processed

      if(profit > 0.0)
      {
         g_consecWins++;
         g_consecLosses = 0;
         g_wins++;
         if(InpVerbose)
            Print(EA_NAME, ": [WIN +", DoubleToString(profit, 2), "]"
                  "  ConsecWins=", g_consecWins);
      }
      else if(profit < 0.0)
      {
         g_consecLosses++;
         g_consecWins  = 0;
         g_losses++;
         if(InpVerbose)
            Print(EA_NAME, ": [LOSS ", DoubleToString(profit, 2), "]"
                  "  ConsecLosses=", g_consecLosses);
      }

      break; // Process only the single most recent deal
   }
}

//+------------------------------------------------------------------+
//|                   ReleaseIndicators()                            |
//|  Frees all indicator handles to prevent memory leaks.            |
//+------------------------------------------------------------------+
void ReleaseIndicators()
{
   if(g_hEMAFast != INVALID_HANDLE) { IndicatorRelease(g_hEMAFast); g_hEMAFast = INVALID_HANDLE; }
   if(g_hEMASlow != INVALID_HANDLE) { IndicatorRelease(g_hEMASlow); g_hEMASlow = INVALID_HANDLE; }
   if(g_hRSI     != INVALID_HANDLE) { IndicatorRelease(g_hRSI);     g_hRSI     = INVALID_HANDLE; }
   if(g_hATR     != INVALID_HANDLE) { IndicatorRelease(g_hATR);     g_hATR     = INVALID_HANDLE; }
}

//+------------------------------------------------------------------+
//|                     RefreshComment()                             |
//|  Renders a live status dashboard on the chart as a comment.      |
//+------------------------------------------------------------------+
void RefreshComment()
{
   double balance  = AccountInfoDouble(ACCOUNT_BALANCE);
   double equity   = AccountInfoDouble(ACCOUNT_EQUITY);
   double floatPL  = equity - balance;
   double growth   = (g_startBal > 0.0) ? ((balance - g_startBal) / g_startBal * 100.0) : 0.0;
   int    buys     = CountPos(POSITION_TYPE_BUY);
   int    sells    = CountPos(POSITION_TYPE_SELL);
   long   spread   = SymbolInfoInteger(_Symbol, SYMBOL_SPREAD);
   string sessStr  = (InpUseSession && !InSession()) ? "⛔ OFF-SESSION" : "✅ IN-SESSION";
   string modeStr  = InpAggressiveMode ? "⚡ AGGRESSIVE" : "🔵 BALANCED";

   string c = StringFormat(
      "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
      "  %s\n"
      "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
      "  💰 Balance : $%-10.2f  (%+.2f%%)\n"
      "  📊 Equity  : $%-10.2f  Float: %+.2f\n"
      "  📉 Max DD  : %.2f%%\n"
      "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
      "  BUY  Pos   : %d / %d\n"
      "  SELL Pos   : %d / %d\n"
      "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
      "  ✅ Wins    : %d   ❌ Losses: %d\n"
      "  🔥 Streak  : +%d wins / -%d losses\n"
      "  📦 Total   : %d trades\n"
      "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n"
      "  Mode    : %s\n"
      "  Session : %s\n"
      "  Spread  : %d pts  (max: %d)\n"
      "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━",
      EA_NAME,
      balance, growth,
      equity, floatPL,
      g_maxDD,
      buys,  InpMaxBuys,
      sells, InpMaxSells,
      g_wins, g_losses,
      g_consecWins, g_consecLosses,
      g_totalTrades,
      modeStr, sessStr,
      (int)spread, (int)InpMaxSpread
   );

   Comment(c);
}

//+------------------------------------------------------------------+
//|                      END OF FILE                                  |
//+------------------------------------------------------------------+