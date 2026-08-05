//+------------------------------------------------------------------+
//|                                                  RiskManager.mqh |
//|                         AURUM EA - Risk Management Module v1.0   |
//|                                                                  |
//|  PURPOSE: Prop-firm-grade risk management for funded accounts.   |
//|                                                                  |
//|  FEATURES:                                                       |
//|   - Percentage-based position sizing (risk per trade)            |
//|   - Daily loss limit (hard stop)                                 |
//|   - Max daily drawdown guard                                     |
//|   - Max trades per day                                           |
//|   - Consecutive loss circuit breaker                             |
//|   - Break-even management                                        |
//|   - Partial close at 1R                                          |
//|   - Trailing stop after structure shift                          |
//|   - ATR-based SL/TP with minimum 1:2 RR enforcement             |
//|   - News event blackout (placeholder)                            |
//+------------------------------------------------------------------+
#ifndef RISK_MANAGER_MQH
#define RISK_MANAGER_MQH

#include <Trade\Trade.mqh>
#include <Trade\SymbolInfo.mqh>

//+------------------------------------------------------------------+
//|  RISK PARAMETERS (configurable via EA inputs)                   |
//+------------------------------------------------------------------+

struct SRiskParams
{
   double   riskPerTradePct;       // % of balance to risk per trade (e.g. 0.5)
   double   maxDailyLossPct;       // Max daily loss before trading halts (e.g. 2.0)
   double   maxOverallDrawdownPct; // Max total drawdown from initial balance (e.g. 5.0)
   int      maxTradesPerDay;       // Hard cap on trades (e.g. 3)
   int      maxConsecutiveLosses;  // Circuit breaker (e.g. 3)
   double   minRRRatio;            // Minimum Reward:Risk (e.g. 2.0)
   double   atrSLMultiplier;       // ATR × this = initial SL distance (e.g. 1.5)
   double   atrTPMultiplier;       // ATR × this = initial TP distance (e.g. 3.0)
   double   partialCloseAtRR;      // Close X% at this RR multiple (e.g. 1.0 = 1R)
   double   partialClosePct;       // What % of position to close (e.g. 50.0)
   double   breakEvenAtRR;         // Move SL to BE after reaching this RR (e.g. 1.0)
   double   breakEvenOffset;       // Offset beyond entry after BE (in points, e.g. 2.0)
   double   trailStartAtRR;        // Begin trailing after this RR (e.g. 1.5)
   double   trailDistanceATR;      // Trail stop = ATR × this factor (e.g. 1.0)
};

//+------------------------------------------------------------------+
//|  DAILY SESSION STATE                                             |
//+------------------------------------------------------------------+

struct SDailyState
{
   double   startOfDayBalance;     // Balance at day open
   double   startOfDayEquity;      // Equity at day open
   int      tradesOpenedToday;     // Count of trades opened today
   int      tradesClosed;          // Closed trades today
   double   realizedPnL;           // Closed P&L today
   int      consecutiveLosses;     // Running streak of losses
   bool     tradingHalted;         // True if any limit was breached
   string   haltReason;            // Why trading was halted
   datetime lastTradeTime;         // Time of last trade
   datetime sessionDate;           // Date this state is for
};

//+------------------------------------------------------------------+
//|  OPEN POSITION TRACKING                                          |
//+------------------------------------------------------------------+

struct SPositionState
{
   ulong    ticket;
   double   entryPrice;
   double   originalSL;
   double   originalTP;
   double   currentSL;
   bool     breakEvenApplied;
   bool     partialCloseDone;
   double   lots;
   int      direction;             // +1 BUY, -1 SELL
   datetime openTime;
   double   peakPrice;             // Highest price reached (for trailing)
};

//+------------------------------------------------------------------+
//|  RISK MANAGER CLASS                                              |
//+------------------------------------------------------------------+

class CRiskManager
{
private:
   SRiskParams     m_params;
   SDailyState     m_daily;
   SPositionState  m_positions[];
   int             m_posCount;
   CTrade          m_trade;
   string          m_symbol;

   //── Normalize lots to broker constraints ────────────────────────
   double NormalizeLots(double lots, const CSymbolInfo &symInfo)
   {
      double minLot  = symInfo.LotsMin();
      double maxLot  = symInfo.LotsMax();
      double lotStep = symInfo.LotsStep();

      lots = MathMax(minLot, MathMin(maxLot, lots));
      lots = MathRound(lots / lotStep) * lotStep;
      return NormalizeDouble(lots, 2);
   }

   //── Find position state by ticket ───────────────────────────────
   int FindPositionIdx(ulong ticket)
   {
      for(int i = 0; i < m_posCount; i++)
         if(m_positions[i].ticket == ticket) return i;
      return -1;
   }

   //── Refresh daily state if new day ──────────────────────────────
   void RefreshDailyStateIfNewDay()
   {
      datetime today = iTime(m_symbol, PERIOD_D1, 0);
      if(today != m_daily.sessionDate)
      {
         m_daily.sessionDate        = today;
         m_daily.startOfDayBalance  = AccountInfoDouble(ACCOUNT_BALANCE);
         m_daily.startOfDayEquity   = AccountInfoDouble(ACCOUNT_EQUITY);
         m_daily.tradesOpenedToday  = 0;
         m_daily.tradesClosed       = 0;
         m_daily.realizedPnL        = 0.0;
         m_daily.consecutiveLosses  = 0;
         m_daily.tradingHalted      = false;
         m_daily.haltReason         = "";
      }
   }

public:
   //── CONSTRUCTOR ─────────────────────────────────────────────────
   CRiskManager(string symbol, const SRiskParams &params)
   {
      m_symbol = symbol;
      m_params = params;
      m_posCount = 0;
      ArrayResize(m_positions, 50);
      ZeroMemory(m_daily);
      m_daily.sessionDate = 0;
      m_trade.SetExpertMagicNumber(202501);
      m_trade.SetDeviationInPoints(30);
   }

   //── SET MAGIC NUMBER ────────────────────────────────────────────
   void SetMagicNumber(ulong magic)
   {
      m_trade.SetExpertMagicNumber(magic);
   }

   //+----------------------------------------------------------------+
   //|  POSITION SIZE CALCULATOR                                       |
   //|  Uses fixed-fraction risk: Lots = (Balance × Risk%) / (SL_pts × TickValue)
   //+----------------------------------------------------------------+
   double CalculateLotSize(double slPoints, const CSymbolInfo &symInfo)
   {
      double balance    = AccountInfoDouble(ACCOUNT_BALANCE);
      double riskAmount = balance * (m_params.riskPerTradePct / 100.0);

      // Tick value: value of 1 tick in account currency
      double tickValue  = symInfo.TickValue();
      double tickSize   = symInfo.TickSize();
      if(tickSize <= 0 || tickValue <= 0) return symInfo.LotsMin();

      // SL in ticks
      double slTicks    = slPoints / tickSize;
      if(slTicks <= 0) return symInfo.LotsMin();

      // Lots = risk amount / (SL in ticks × tick value per lot)
      double lots = riskAmount / (slTicks * tickValue);

      return NormalizeLots(lots, symInfo);
   }

   //+----------------------------------------------------------------+
   //|  ATR-BASED SL CALCULATION                                       |
   //+----------------------------------------------------------------+
   double CalculateSL(int direction, double entryPrice, double atr,
                      double structureLevel = 0.0)
   {
      double atrSL = atr * m_params.atrSLMultiplier;

      if(direction > 0) // BUY
      {
         double sl = entryPrice - atrSL;
         // Use structure low if it gives better SL (further below entry)
         if(structureLevel > 0 && structureLevel < sl)
            sl = structureLevel - (atr * 0.3); // Buffer below structure
         return NormalizeDouble(sl, _Digits);
      }
      else // SELL
      {
         double sl = entryPrice + atrSL;
         if(structureLevel > 0 && structureLevel > sl)
            sl = structureLevel + (atr * 0.3);
         return NormalizeDouble(sl, _Digits);
      }
   }

   //+----------------------------------------------------------------+
   //|  ATR-BASED TP CALCULATION                                       |
   //+----------------------------------------------------------------+
   double CalculateTP(int direction, double entryPrice, double slPrice,
                      double targetLiqLevel = 0.0)
   {
      double slDist = MathAbs(entryPrice - slPrice);
      double minTP  = slDist * m_params.minRRRatio;

      double tp;
      if(direction > 0) // BUY
      {
         tp = entryPrice + (slDist * m_params.atrTPMultiplier);
         if(targetLiqLevel > 0 && targetLiqLevel > entryPrice + minTP)
            tp = MathMin(tp, targetLiqLevel - _Point * 10);
      }
      else // SELL
      {
         tp = entryPrice - (slDist * m_params.atrTPMultiplier);
         if(targetLiqLevel > 0 && targetLiqLevel < entryPrice - minTP)
            tp = MathMax(tp, targetLiqLevel + _Point * 10);
      }

      // Enforce minimum RR
      if(direction > 0 && tp < entryPrice + minTP) tp = entryPrice + minTP;
      if(direction < 0 && tp > entryPrice - minTP) tp = entryPrice - minTP;

      return NormalizeDouble(tp, _Digits);
   }

   //+----------------------------------------------------------------+
   //|  VALIDATE RISK:REWARD RATIO                                     |
   //+----------------------------------------------------------------+
   bool ValidateRR(double entry, double sl, double tp)
   {
      double risk   = MathAbs(entry - sl);
      double reward = MathAbs(tp - entry);
      if(risk <= 0) return false;
      return (reward / risk) >= m_params.minRRRatio;
   }

   //+----------------------------------------------------------------+
   //|  DAILY RISK CHECKS – returns false if trading should be halted  |
   //+----------------------------------------------------------------+
   bool CanTrade(string &reason)
   {
      RefreshDailyStateIfNewDay();

      // Already halted?
      if(m_daily.tradingHalted)
      {
         reason = "HALTED: " + m_daily.haltReason;
         return false;
      }

      double balance = AccountInfoDouble(ACCOUNT_BALANCE);
      double equity  = AccountInfoDouble(ACCOUNT_EQUITY);

      // 1. Daily loss limit
      double dailyLoss = m_daily.startOfDayEquity - equity;
      double dailyLossLimit = m_daily.startOfDayEquity * (m_params.maxDailyLossPct / 100.0);
      if(dailyLoss >= dailyLossLimit)
      {
         m_daily.tradingHalted = true;
         m_daily.haltReason    = StringFormat("Daily loss limit %.1f%% breached (Loss=%.2f, Limit=%.2f)",
                                              m_params.maxDailyLossPct, dailyLoss, dailyLossLimit);
         reason = m_daily.haltReason;
         return false;
      }

      // 2. Overall drawdown limit
      double startBalance    = m_daily.startOfDayBalance; // Use day-start balance as reference
      double overallLossLimit = startBalance * (m_params.maxOverallDrawdownPct / 100.0);
      double overallLoss     = startBalance - equity;
      if(overallLoss >= overallLossLimit)
      {
         m_daily.tradingHalted = true;
         m_daily.haltReason    = StringFormat("Overall drawdown limit %.1f%% breached",
                                              m_params.maxOverallDrawdownPct);
         reason = m_daily.haltReason;
         return false;
      }

      // 3. Max trades per day
      if(m_daily.tradesOpenedToday >= m_params.maxTradesPerDay)
      {
         reason = StringFormat("Max %d trades/day reached", m_params.maxTradesPerDay);
         return false;
      }

      // 4. Consecutive loss circuit breaker
      if(m_daily.consecutiveLosses >= m_params.maxConsecutiveLosses)
      {
         m_daily.tradingHalted = true;
         m_daily.haltReason    = StringFormat("%d consecutive losses – circuit breaker triggered",
                                              m_params.maxConsecutiveLosses);
         reason = m_daily.haltReason;
         return false;
      }

      reason = "OK";
      return true;
   }

   //── Register a trade opening ────────────────────────────────────
   void OnTradeOpened(ulong ticket, double entry, double sl, double tp,
                      int direction, double lots)
   {
      RefreshDailyStateIfNewDay();
      m_daily.tradesOpenedToday++;
      m_daily.lastTradeTime = TimeCurrent();

      // Register position for management
      if(m_posCount < ArraySize(m_positions))
      {
         int idx = m_posCount++;
         m_positions[idx].ticket           = ticket;
         m_positions[idx].entryPrice       = entry;
         m_positions[idx].originalSL       = sl;
         m_positions[idx].originalTP       = tp;
         m_positions[idx].currentSL        = sl;
         m_positions[idx].breakEvenApplied = false;
         m_positions[idx].partialCloseDone = false;
         m_positions[idx].lots             = lots;
         m_positions[idx].direction        = direction;
         m_positions[idx].openTime         = TimeCurrent();
         m_positions[idx].peakPrice        = entry;
      }
   }

   //── Register a trade close ──────────────────────────────────────
   void OnTradeClosed(ulong ticket, double profit)
   {
      m_daily.tradesClosed++;
      m_daily.realizedPnL += profit;

      if(profit < 0)
         m_daily.consecutiveLosses++;
      else
         m_daily.consecutiveLosses = 0;

      // Remove from tracking array
      int idx = FindPositionIdx(ticket);
      if(idx >= 0)
      {
         for(int i = idx; i < m_posCount - 1; i++)
            m_positions[i] = m_positions[i + 1];
         m_posCount--;
      }
   }

   //+----------------------------------------------------------------+
   //|  MANAGE OPEN POSITIONS: BE, Partial Close, Trailing Stop       |
   //+----------------------------------------------------------------+
   void ManageOpenPositions(double atr)
   {
      for(int i = 0; i < m_posCount; i++)
      {
         // MQL5 does not support reference binding to array elements;
         // access m_positions[i] directly throughout.
         if(!PositionSelectByTicket(m_positions[i].ticket)) continue;

         double currentPrice = (m_positions[i].direction > 0) ?
                               SymbolInfoDouble(m_symbol, SYMBOL_BID) :
                               SymbolInfoDouble(m_symbol, SYMBOL_ASK);

         double risk = MathAbs(m_positions[i].entryPrice - m_positions[i].originalSL);
         if(risk <= 0) continue;

         double pnlPoints = (m_positions[i].direction > 0) ?
                            (currentPrice - m_positions[i].entryPrice) :
                            (m_positions[i].entryPrice - currentPrice);
         double rrAchieved = pnlPoints / risk;

         // Update peak price (for trailing)
         if(m_positions[i].direction > 0 && currentPrice > m_positions[i].peakPrice)
            m_positions[i].peakPrice = currentPrice;
         if(m_positions[i].direction < 0 && currentPrice < m_positions[i].peakPrice)
            m_positions[i].peakPrice = currentPrice;

         // ── PARTIAL CLOSE AT 1R ────────────────────────────────────────────
         if(!m_positions[i].partialCloseDone && rrAchieved >= m_params.partialCloseAtRR)
         {
            double closeLots = NormalizeDouble(
               m_positions[i].lots * (m_params.partialClosePct / 100.0), _Digits);
            if(closeLots >= SymbolInfoDouble(m_symbol, SYMBOL_VOLUME_MIN))
            {
               if(m_trade.PositionClosePartial(m_positions[i].ticket, closeLots))
               {
                  m_positions[i].partialCloseDone = true;
                  m_positions[i].lots = PositionGetDouble(POSITION_VOLUME);
                  Print("[RiskMgr] Partial close ", closeLots, " lots at ",
                        rrAchieved, "R  Ticket=", m_positions[i].ticket);
               }
            }
         }

         // ── BREAK-EVEN ────────────────────────────────────────────────
         if(!m_positions[i].breakEvenApplied && rrAchieved >= m_params.breakEvenAtRR)
         {
            double newSL = m_positions[i].entryPrice +
                           (m_positions[i].direction > 0 ? 1 : -1) *
                           m_params.breakEvenOffset * _Point * 10;
            newSL = NormalizeDouble(newSL, _Digits);

            bool isBetter = (m_positions[i].direction > 0) ?
                            (newSL > m_positions[i].currentSL) :
                            (newSL < m_positions[i].currentSL);
            if(isBetter &&
               m_trade.PositionModify(m_positions[i].ticket, newSL, m_positions[i].originalTP))
            {
               m_positions[i].currentSL        = newSL;
               m_positions[i].breakEvenApplied = true;
               Print("[RiskMgr] Break-even applied for ticket=",
                     m_positions[i].ticket, "  SL=", newSL);
            }
         }

         // ── TRAILING STOP (ATR-BASED) ────────────────────────────────────
         if(rrAchieved >= m_params.trailStartAtRR)
         {
            double trailDist = atr * m_params.trailDistanceATR;
            double newSL;

            if(m_positions[i].direction > 0)
            {
               newSL = m_positions[i].peakPrice - trailDist;
               newSL = NormalizeDouble(newSL, _Digits);
               if(newSL > m_positions[i].currentSL &&
                  m_trade.PositionModify(m_positions[i].ticket, newSL, m_positions[i].originalTP))
                  m_positions[i].currentSL = newSL;
            }
            else
            {
               newSL = m_positions[i].peakPrice + trailDist;
               newSL = NormalizeDouble(newSL, _Digits);
               if(newSL < m_positions[i].currentSL &&
                  m_trade.PositionModify(m_positions[i].ticket, newSL, m_positions[i].originalTP))
                  m_positions[i].currentSL = newSL;
            }
         }
      }
   }

   //── GETTERS ─────────────────────────────────────────────────────
   SDailyState GetDailyState()  { return m_daily; }
   int         TradesOpenedToday() { return m_daily.tradesOpenedToday; }
   bool        IsTradingHalted()   { return m_daily.tradingHalted; }

   //── FORCE HALT (e.g., news event) ───────────────────────────────
   void ForceHalt(string reason)
   {
      m_daily.tradingHalted = true;
      m_daily.haltReason    = reason;
      Print("[RiskMgr] TRADING HALTED: ", reason);
   }

   //── RESUME TRADING ──────────────────────────────────────────────
   void ResumeTrading()
   {
      m_daily.tradingHalted = false;
      m_daily.haltReason    = "";
   }
};

#endif // RISK_MANAGER_MQH
//+------------------------------------------------------------------+
