//+------------------------------------------------------------------+
//|                                                TradeExecutor.mqh |
//|                         AURUM EA - Trade Execution Module v1.0   |
//|                                                                  |
//|  PURPOSE: Clean, atomic trade execution with slippage control,  |
//|           re-quote handling, and execution logging.              |
//|                                                                  |
//|  FEATURES:                                                       |
//|   - Market and Limit order placement                             |
//|   - Automatic spread validation                                  |
//|   - Retries on re-quotes / off-quotes                            |
//|   - SL/TP normalization to broker precision                      |
//|   - Magic number tagging for bot trade isolation                 |
//|   - Trade journaling to CSV                                      |
//|   - Session filter (London + NY only)                            |
//|   - News blackout period support                                  |
//+------------------------------------------------------------------+
#ifndef TRADE_EXECUTOR_MQH
#define TRADE_EXECUTOR_MQH

#include <Trade\Trade.mqh>
#include <Trade\SymbolInfo.mqh>
#include <Trade\PositionInfo.mqh>

//+------------------------------------------------------------------+
//|  TRADE SIGNAL STRUCTURE                                          |
//+------------------------------------------------------------------+

struct STradeSignal
{
   int      direction;          // +1 = BUY, -1 = SELL, 0 = NONE/HOLD
   double   entryPrice;         // 0 = market order
   double   sl;                 // Stop loss price
   double   tp;                 // Take profit price (full target)
   double   lots;               // Position size from RiskManager
   string   label;              // Signal source label (e.g. "SWEEP_ABSORPTION")
   string   reason;             // Human readable reasoning
   double   rrRatio;            // Pre-calculated R:R
};

//+------------------------------------------------------------------+
//|  EXECUTION RESULT STRUCTURE                                      |
//+------------------------------------------------------------------+

struct SExecutionResult
{
   bool     success;
   ulong    ticket;
   double   executionPrice;
   double   slippage;          // In points
   string   error;
   int      retcode;
};

//+------------------------------------------------------------------+
//|  SESSION FILTER                                                  |
//+------------------------------------------------------------------+

struct SSessionFilter
{
   int   londonOpenHour;    // UTC hour (default 7)
   int   londonCloseHour;   // UTC hour (default 12 = pre-NY overlap)
   int   nyOpenHour;        // UTC hour (default 12)
   int   nyCloseHour;       // UTC hour (default 20)
   bool  allowLondon;
   bool  allowNY;
   bool  allowOverlap;      // London-NY overlap 12:00–16:00 UTC (highest volume)
};

//+------------------------------------------------------------------+
//|  TRADE EXECUTOR CLASS                                            |
//+------------------------------------------------------------------+

class CTradeExecutor
{
private:
   CTrade         m_trade;
   CSymbolInfo    m_symInfo;
   CPositionInfo  m_posInfo;
   string         m_symbol;
   ulong          m_magic;
   int            m_maxRetries;
   int            m_deviationPoints;
   double         m_maxSpreadPoints;   // Max allowed spread for entry
   SSessionFilter m_session;
   bool           m_newsBlackout;
   datetime       m_newsBlackoutUntil;
   string         m_journalFile;

   //── Normalize price to broker tick size ─────────────────────────
   double NormalizePrice(double price)
   {
      return NormalizeDouble(price, (int)SymbolInfoInteger(m_symbol, SYMBOL_DIGITS));
   }

   //── Validate spread is within acceptable range ──────────────────
   bool ValidateSpread()
   {
      double ask   = SymbolInfoDouble(m_symbol, SYMBOL_ASK);
      double bid   = SymbolInfoDouble(m_symbol, SYMBOL_BID);
      double point = SymbolInfoDouble(m_symbol, SYMBOL_POINT);
      double spreadPts = (ask - bid) / point;

      if(spreadPts > m_maxSpreadPoints)
      {
         Print("[Executor] Spread too wide: ", spreadPts, " pts (max=", m_maxSpreadPoints, ")");
         return false;
      }
      return true;
   }

   //── Write trade journal entry to CSV ─────────────────────────────────
   void JournalEntry(const STradeSignal &sig, const SExecutionResult &res)
   {
      // MQL5 has no FILE_APPEND flag. To append: open read+write, seek to end.
      int fh = FileOpen(m_journalFile, FILE_READ | FILE_WRITE | FILE_CSV |
                        FILE_SHARE_READ | FILE_ANSI);
      if(fh == INVALID_HANDLE) return;
      FileSeek(fh, 0, SEEK_END);  // move write cursor to end of file

      FileWrite(fh,
         TimeToString(TimeCurrent(), TIME_DATE | TIME_MINUTES),
         m_symbol,
         (sig.direction > 0 ? "BUY" : "SELL"),
         DoubleToString(sig.entryPrice, _Digits),
         DoubleToString(sig.sl, _Digits),
         DoubleToString(sig.tp, _Digits),
         DoubleToString(sig.lots, 2),
         DoubleToString(sig.rrRatio, 2),
         sig.label,
         sig.reason,
         (res.success ? "OK" : "FAILED"),
         IntegerToString(res.retcode),
         IntegerToString((long)res.ticket),
         DoubleToString(res.executionPrice, _Digits),
         DoubleToString(res.slippage, 1)
      );
      FileClose(fh);
   }

public:
   //── CONSTRUCTOR ─────────────────────────────────────────────────
   CTradeExecutor(string symbol, ulong magic,
                  int maxRetries       = 3,
                  int deviationPts     = 30,
                  double maxSpreadPts  = 25.0)
   {
      m_symbol          = symbol;
      m_magic           = magic;
      m_maxRetries      = maxRetries;
      m_deviationPoints = deviationPts;
      m_maxSpreadPoints = maxSpreadPts;
      m_newsBlackout    = false;
      m_newsBlackoutUntil = 0;
      m_journalFile     = "AURUM_TradeJournal.csv";

      m_trade.SetExpertMagicNumber(magic);
      m_trade.SetDeviationInPoints(deviationPts);
      m_trade.SetTypeFilling(ORDER_FILLING_FOK);  // Fill or Kill for CFDs
      m_trade.SetAsyncMode(false);

      m_symInfo.Name(symbol);

      // Default session: London + NY (UTC)
      m_session.londonOpenHour  = 7;
      m_session.londonCloseHour = 16;
      m_session.nyOpenHour      = 12;
      m_session.nyCloseHour     = 20;
      m_session.allowLondon     = true;
      m_session.allowNY         = true;
      m_session.allowOverlap    = true;

      // Write journal header if file is new
      int fh = FileOpen(m_journalFile, FILE_READ | FILE_ANSI);
      if(fh == INVALID_HANDLE)
      {
         fh = FileOpen(m_journalFile, FILE_WRITE | FILE_CSV | FILE_ANSI);
         if(fh != INVALID_HANDLE)
         {
            FileWrite(fh, "DateTime","Symbol","Dir","Entry","SL","TP","Lots","RR","Label",
                      "Reason","Status","RetCode","Ticket","ExecPrice","SlippagePts");
            FileClose(fh);
         }
      }
      else FileClose(fh);
   }

   //── CONFIGURE SESSION FILTER ────────────────────────────────────
   void SetSessionFilter(const SSessionFilter &session)
   {
      m_session = session;
   }

   //+----------------------------------------------------------------+
   //|  SESSION CHECK – is current time within allowed trading hours? |
   //+----------------------------------------------------------------+
   bool IsSessionActive()
   {
      MqlDateTime dt;
      TimeToStruct(TimeGMT(), dt);
      int hour = dt.hour;

      // London window
      bool inLondon = m_session.allowLondon &&
                      hour >= m_session.londonOpenHour &&
                      hour <  m_session.londonCloseHour;

      // NY window
      bool inNY     = m_session.allowNY &&
                      hour >= m_session.nyOpenHour &&
                      hour <  m_session.nyCloseHour;

      return (inLondon || inNY);
   }

   //+----------------------------------------------------------------+
   //|  NEWS BLACKOUT MANAGEMENT                                       |
   //+----------------------------------------------------------------+
   void SetNewsBlackout(datetime untilTime)
   {
      m_newsBlackout      = true;
      m_newsBlackoutUntil = untilTime;
      Print("[Executor] News blackout active until: ", TimeToString(untilTime));
   }

   bool IsNewsBlackoutActive()
   {
      if(!m_newsBlackout) return false;
      if(TimeCurrent() > m_newsBlackoutUntil)
      {
         m_newsBlackout = false;
         Print("[Executor] News blackout lifted.");
         return false;
      }
      return true;
   }

   //+----------------------------------------------------------------+
   //|  EXECUTE MARKET ORDER                                           |
   //+----------------------------------------------------------------+
   SExecutionResult ExecuteMarket(const STradeSignal &sig)
   {
      SExecutionResult res = {false, 0, 0, 0, "", 0};

      // ── PRE-EXECUTION CHECKS ──────────────────────────────────────
      if(!IsSessionActive())
      {
         res.error = "Outside trading session (London/NY only)";
         return res;
      }

      if(IsNewsBlackoutActive())
      {
         res.error = "News blackout active";
         return res;
      }

      if(!ValidateSpread())
      {
         res.error = "Spread too wide";
         return res;
      }

      m_symInfo.RefreshRates();

      // ── NORMALIZE PRICES ──────────────────────────────────────────
      double sl   = NormalizePrice(sig.sl);
      double tp   = NormalizePrice(sig.tp);
      double lots = sig.lots;

      // Validate SL/TP are on the correct side of current price
      double ask = m_symInfo.Ask();
      double bid = m_symInfo.Bid();

      if(sig.direction > 0) // BUY
      {
         if(sl >= ask)
         {
            res.error = StringFormat("Invalid BUY SL (%.5f >= ask %.5f)", sl, ask);
            return res;
         }
         if(tp <= ask)
         {
            res.error = StringFormat("Invalid BUY TP (%.5f <= ask %.5f)", tp, ask);
            return res;
         }
      }
      else // SELL
      {
         if(sl <= bid)
         {
            res.error = StringFormat("Invalid SELL SL (%.5f <= bid %.5f)", sl, bid);
            return res;
         }
         if(tp >= bid)
         {
            res.error = StringFormat("Invalid SELL TP (%.5f >= bid %.5f)", tp, bid);
            return res;
         }
      }

      // ── RETRY LOOP ───────────────────────────────────────────────
      for(int attempt = 1; attempt <= m_maxRetries; attempt++)
      {
         bool ok = false;
         if(sig.direction > 0)
            ok = m_trade.Buy(lots, m_symbol, 0, sl, tp,
                             StringFormat("AURUM|%s|%.2fR", sig.label, sig.rrRatio));
         else
            ok = m_trade.Sell(lots, m_symbol, 0, sl, tp,
                              StringFormat("AURUM|%s|%.2fR", sig.label, sig.rrRatio));

         int retcode = (int)m_trade.ResultRetcode();

         if(ok && retcode == TRADE_RETCODE_DONE)
         {
            res.success        = true;
            res.ticket         = m_trade.ResultOrder();
            res.executionPrice = m_trade.ResultPrice();
            res.retcode        = retcode;

            // Slippage = |execution - requested|
            double requested = (sig.direction > 0) ? ask : bid;
            res.slippage = MathAbs(res.executionPrice - requested) /
                           SymbolInfoDouble(m_symbol, SYMBOL_POINT);

            Print(StringFormat("[Executor] ✅ %s %s %.2f lots  SL=%.5f TP=%.5f  Ticket=%d  Slip=%.1f pts",
                               (sig.direction > 0 ? "BUY" : "SELL"), m_symbol, lots, sl, tp,
                               res.ticket, res.slippage));
            break;
         }

         // Retryable codes (REQUOTE=10004, PRICE_OFF=10006)
         if(retcode == TRADE_RETCODE_REQUOTE ||
            retcode == TRADE_RETCODE_PRICE_OFF)
         {
            Print(StringFormat("[Executor] Retryable error (%d), attempt %d/%d",
                               retcode, attempt, m_maxRetries));
            Sleep(200 * attempt);
            m_symInfo.RefreshRates();
            continue;
         }

         // Non-retryable error
         res.error   = StringFormat("Retcode=%d: %s", retcode, m_trade.ResultComment());
         res.retcode = retcode;
         Print("[Executor] ❌ Trade failed: ", res.error);
         break;
      }

      JournalEntry(sig, res);
      return res;
   }

   //+----------------------------------------------------------------+
   //|  EXECUTE LIMIT ORDER                                            |
   //+----------------------------------------------------------------+
   SExecutionResult ExecuteLimit(const STradeSignal &sig, datetime expiry = 0)
   {
      SExecutionResult res = {false, 0, 0, 0, "", 0};

      if(!IsSessionActive())  { res.error = "Outside session";   return res; }
      if(IsNewsBlackoutActive()) { res.error = "News blackout";  return res; }

      m_symInfo.RefreshRates();

      double entry = NormalizePrice(sig.entryPrice);
      double sl    = NormalizePrice(sig.sl);
      double tp    = NormalizePrice(sig.tp);
      double lots  = sig.lots;

      ENUM_ORDER_TYPE orderType = (sig.direction > 0) ? ORDER_TYPE_BUY_LIMIT
                                                       : ORDER_TYPE_SELL_LIMIT;

      bool ok = m_trade.OrderOpen(m_symbol, orderType, lots,
                                  0, entry, sl, tp,
                                  ORDER_TIME_SPECIFIED, expiry,
                                  StringFormat("AURUM|%s|%.2fR", sig.label, sig.rrRatio));

      res.retcode = (int)m_trade.ResultRetcode();
      if(ok && res.retcode == TRADE_RETCODE_DONE)
      {
         res.success        = true;
         res.ticket         = m_trade.ResultOrder();
         res.executionPrice = entry;
         Print(StringFormat("[Executor] ✅ LIMIT %s %.5f lots=%.2f SL=%.5f TP=%.5f Ticket=%d",
                            (sig.direction > 0 ? "BUY" : "SELL"), entry, lots, sl, tp, res.ticket));
      }
      else
      {
         res.error = StringFormat("Limit order failed: Retcode=%d %s",
                                  res.retcode, m_trade.ResultComment());
         Print("[Executor] ❌ ", res.error);
      }

      JournalEntry(sig, res);
      return res;
   }

   //+----------------------------------------------------------------+
   //|  CLOSE POSITION BY TICKET                                       |
   //+----------------------------------------------------------------+
   bool ClosePosition(ulong ticket, string reason = "")
   {
      if(m_trade.PositionClose(ticket))
      {
         Print(StringFormat("[Executor] Closed ticket=%d  Reason=%s", ticket, reason));
         return true;
      }
      Print(StringFormat("[Executor] Failed to close ticket=%d  Retcode=%d",
                         ticket, m_trade.ResultRetcode()));
      return false;
   }

   //+----------------------------------------------------------------+
   //|  CLOSE ALL POSITIONS FOR SYMBOL                                 |
   //+----------------------------------------------------------------+
   void CloseAll(string reason = "Emergency")
   {
      for(int i = PositionsTotal() - 1; i >= 0; i--)
      {
         if(m_posInfo.SelectByIndex(i) &&
            m_posInfo.Symbol() == m_symbol &&
            m_posInfo.Magic() == m_magic)
         {
            ClosePosition(m_posInfo.Ticket(), reason);
         }
      }
   }

   //+----------------------------------------------------------------+
   //|  COUNT OPEN POSITIONS (bot only)                                |
   //+----------------------------------------------------------------+
   int CountOpenPositions()
   {
      int count = 0;
      for(int i = 0; i < PositionsTotal(); i++)
      {
         if(m_posInfo.SelectByIndex(i) &&
            m_posInfo.Symbol() == m_symbol &&
            m_posInfo.Magic() == m_magic)
            count++;
      }
      return count;
   }

   //+----------------------------------------------------------------+
   //|  COUNT OPEN POSITIONS BY DIRECTION                              |
   //+----------------------------------------------------------------+
   int CountOpenPositionsByDir(int direction)
   {
      int count = 0;
      ENUM_POSITION_TYPE pt = (direction > 0) ? POSITION_TYPE_BUY : POSITION_TYPE_SELL;
      for(int i = 0; i < PositionsTotal(); i++)
      {
         if(m_posInfo.SelectByIndex(i) &&
            m_posInfo.Symbol() == m_symbol &&
            m_posInfo.Magic() == m_magic &&
            m_posInfo.PositionType() == pt)
            count++;
      }
      return count;
   }
   
   //── Accessors ───────────────────────────────────────────────────
   CTrade* GetTrade()    { return &m_trade; }
   string  GetSymbol()   { return m_symbol; }
   ulong   GetMagic()    { return m_magic; }
};

#endif // TRADE_EXECUTOR_MQH
//+------------------------------------------------------------------+
