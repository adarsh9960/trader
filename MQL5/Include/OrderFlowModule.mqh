//+------------------------------------------------------------------+
//|                                             OrderFlowModule.mqh  |
//|                         AURUM EA - Order Flow Engine v1.0        |
//|                                                                  |
//|  PURPOSE: Synthetic order flow analysis via tick-data delta.     |
//|  Approximates institutional footprint without centralized L2.    |
//|                                                                  |
//|  METHODOLOGY:                                                    |
//|   - Up-tick  (price >= last ask) → buyer aggression             |
//|   - Down-tick (price <= last bid) → seller aggression            |
//|   - Rolling delta window tracks cumulative buy/sell pressure     |
//|                                                                  |
//|  DETECTS:                                                        |
//|   1. Liquidity Sweep  – price violates key level                 |
//|   2. Absorption       – high vol + delta, but price stalls       |
//|   3. Imbalance        – one-sided delta surge                    |
//|   4. Exhaustion       – delta weakens near key level             |
//|                                                                  |
//|  LIMITATIONS:                                                    |
//|   - MT5 tick feed is broker-side (not centralized CME/ECN)       |
//|   - Spread widening during thin markets distorts delta           |
//|   - Cannot distinguish iceberg orders from market orders         |
//|   - Best used as CONFIRMATION, not primary signal                |
//|                                                                  |
//|  EXTERNAL API HOOK: See ExternalOrderFlowConnector section       |
//+------------------------------------------------------------------+
#ifndef ORDER_FLOW_MODULE_MQH
#define ORDER_FLOW_MODULE_MQH

#include <Trade\SymbolInfo.mqh>

//───────────────────────────────────────────────────────────────────
// ENUMERATIONS
//───────────────────────────────────────────────────────────────────

enum ENUM_TICK_DIRECTION
{
   TICK_UP    = 1,   // Buyer aggressor (uptick)
   TICK_DOWN  = -1,  // Seller aggressor (downtick)
   TICK_NONE  = 0    // No change / spread fill
};

enum ENUM_OF_SIGNAL
{
   OF_NONE        = 0,   // No signal
   OF_ABSORPTION  = 1,   // High vol + opposing delta → stall
   OF_IMBALANCE   = 2,   // Strong one-sided delta surge
   OF_EXHAUSTION  = 3,   // Delta weakening at key level
   OF_SWEEP       = 4    // Price violated key liquidity level
};

enum ENUM_DELTA_BIAS
{
   DELTA_NEUTRAL    = 0,
   DELTA_BULLISH    = 1,   // Cumulative delta positive
   DELTA_BEARISH    = -1   // Cumulative delta negative
};

//───────────────────────────────────────────────────────────────────
// TICK RECORD STRUCTURE
//───────────────────────────────────────────────────────────────────

struct STickRecord
{
   datetime       time;
   double         bid;
   double         ask;
   double         last;        // Last traded price
   ulong          volume;      // Tick volume (ulong matches MqlTick.volume)
   ENUM_TICK_DIRECTION direction;
   double         delta;       // +volume for buy, -volume for sell
};

//───────────────────────────────────────────────────────────────────
// DELTA WINDOW SNAPSHOT
//───────────────────────────────────────────────────────────────────

struct SDeltaSnapshot
{
   double   cumulativeDelta;    // Net delta over the window
   double   totalVolume;        // Total volume over window
   double   maxDelta;           // Peak bullish delta in window
   double   minDelta;           // Peak bearish delta in window
   double   deltaStrength;      // |cumulativeDelta| / totalVolume  (0–1)
   bool     isImbalanced;       // true if deltaStrength > threshold
   bool     isExhausted;        // true if delta fading after surge
   ENUM_DELTA_BIAS bias;
};

//───────────────────────────────────────────────────────────────────
// ORDER FLOW ENGINE CLASS
//───────────────────────────────────────────────────────────────────

class COrderFlowEngine
{
private:
   //── Core state ──────────────────────────────────────────────────
   string            m_symbol;
   int               m_windowSize;          // Rolling tick window (e.g., 200)
   STickRecord       m_ticks[];             // Circular tick buffer
   int               m_tickHead;            // Head pointer for circular buffer
   int               m_tickCount;           // Ticks filled so far
   
   //── Last tick snapshot ──────────────────────────────────────────
   double            m_lastBid;
   double            m_lastAsk;
   double            m_lastLast;
   
   //── Absorption detection state ──────────────────────────────────
   double            m_absorptionVolumeThreshold;   // Vol spike multiplier (e.g. 2.0x avg)
   double            m_absorptionDeltaRatio;         // Min opposing delta ratio (0.4 = 40%)
   
   //── Imbalance detection ─────────────────────────────────────────
   double            m_imbalanceThreshold;           // deltaStrength > this → imbalance
   
   //── Exhaustion detection ────────────────────────────────────────
   int               m_exhaustionLookback;           // Compare last N ticks vs prior N
   
   //── Average volume reference ────────────────────────────────────
   double            m_avgTickVolume;
   double            m_volumeEMA;                    // EMA of tick volume
   double            m_volumeEMAAlpha;               // EMA smoothing factor

   //── PRIVATE HELPERS ─────────────────────────────────────────────

   ENUM_TICK_DIRECTION ClassifyTick(const MqlTick &tick)
   {
      // Compare against last known price to infer direction
      // Up-tick: price moved up → buyer lifted the ask
      // Down-tick: price moved down → seller hit the bid
      if(tick.last > m_lastLast && m_lastLast > 0)
         return TICK_UP;
      if(tick.last < m_lastLast && m_lastLast > 0)
         return TICK_DOWN;
      
      // Fallback: compare to mid-spread
      double mid = (tick.bid + tick.ask) / 2.0;
      if(tick.last >= tick.ask)    return TICK_UP;    // Aggressive buy
      if(tick.last <= tick.bid)    return TICK_DOWN;  // Aggressive sell
      if(tick.last > mid)          return TICK_UP;
      if(tick.last < mid)          return TICK_DOWN;
      return TICK_NONE;
   }

   //── Get tick at circular buffer index ───────────────────────────
   // Returns by value: MQL5 does not support returning a reference
   // to an array element from a method (unlike C++).
   STickRecord GetTick(int index)
   {
      // index 0 = oldest, index m_tickCount-1 = newest
      int real = (m_tickHead - m_tickCount + index + m_windowSize * 2) % m_windowSize;
      return m_ticks[real];
   }

   //── Update volume EMA ────────────────────────────────────────────
   void UpdateVolumeEMA(double volume)
   {
      if(m_volumeEMA == 0)
         m_volumeEMA = volume;
      else
         m_volumeEMA = m_volumeEMAAlpha * volume + (1.0 - m_volumeEMAAlpha) * m_volumeEMA;
      m_avgTickVolume = m_volumeEMA;
   }

public:
   //── CONSTRUCTOR ─────────────────────────────────────────────────
   COrderFlowEngine(string symbol,
                    int windowSize            = 300,
                    double absorptionVolMult  = 2.0,
                    double absorptionDelta    = 0.35,
                    double imbalanceThresh    = 0.65,
                    int    exhaustionLookback = 50)
   {
      m_symbol                  = symbol;
      m_windowSize              = windowSize;
      m_tickHead                = 0;
      m_tickCount               = 0;
      m_lastBid                 = 0;
      m_lastAsk                 = 0;
      m_lastLast                = 0;
      m_absorptionVolumeThreshold = absorptionVolMult;
      m_absorptionDeltaRatio    = absorptionDelta;
      m_imbalanceThreshold      = imbalanceThresh;
      m_exhaustionLookback      = exhaustionLookback;
      m_avgTickVolume           = 1.0;
      m_volumeEMA               = 0;
      m_volumeEMAAlpha          = 2.0 / (20.0 + 1.0); // 20-period EMA

      ArrayResize(m_ticks, windowSize);
   }

   //── PROCESS NEW TICK ────────────────────────────────────────────
   // Call this from OnTick() handler in the EA
   void OnTick(const MqlTick &tick)
   {
      // Guard: skip zero-volume ticks (quote-only)
      if(tick.volume == 0 && tick.last == 0) return;
      
      STickRecord rec;
      rec.time      = tick.time;
      rec.bid       = tick.bid;
      rec.ask       = tick.ask;
      rec.last      = (tick.last > 0) ? tick.last : (tick.bid + tick.ask) / 2.0;
      rec.volume    = (tick.volume > 0) ? tick.volume : 1;
      rec.direction = ClassifyTick(tick);
      
      // Delta: positive for buys, negative for sells
      rec.delta = (rec.direction == TICK_UP)   ?  (double)rec.volume :
                  (rec.direction == TICK_DOWN)  ? -(double)rec.volume : 0.0;

      // Store in circular buffer
      m_ticks[m_tickHead] = rec;
      m_tickHead = (m_tickHead + 1) % m_windowSize;
      if(m_tickCount < m_windowSize) m_tickCount++;

      // Update EMA of volume
      UpdateVolumeEMA((double)rec.volume);

      // Update last seen values
      m_lastBid  = tick.bid;
      m_lastAsk  = tick.ask;
      m_lastLast = rec.last;
   }

   //── COMPUTE DELTA SNAPSHOT ──────────────────────────────────────
   // Summarises the current rolling window
   SDeltaSnapshot GetDeltaSnapshot(int lookback = 0)
   {
      SDeltaSnapshot snap = {};
      
      int count = (lookback > 0 && lookback <= m_tickCount) ? lookback : m_tickCount;
      if(count == 0) return snap;

      double cumDelta = 0;
      double totalVol = 0;
      double maxDelta = -DBL_MAX;
      double minDelta =  DBL_MAX;
      double runningDelta = 0;

      int start = m_tickCount - count;
      for(int i = start; i < m_tickCount; i++)
      {
         STickRecord rec = GetTick(i);  // copy by value (MQL5: no ref-to-temp)
         cumDelta     += rec.delta;
         totalVol     += (double)rec.volume;
         runningDelta += rec.delta;
         if(runningDelta > maxDelta) maxDelta = runningDelta;
         if(runningDelta < minDelta) minDelta = runningDelta;
      }

      snap.cumulativeDelta = cumDelta;
      snap.totalVolume     = totalVol;
      snap.maxDelta        = maxDelta;
      snap.minDelta        = minDelta;
      snap.deltaStrength   = (totalVol > 0) ? MathAbs(cumDelta) / totalVol : 0;
      snap.isImbalanced    = (snap.deltaStrength >= m_imbalanceThreshold);
      snap.bias = (cumDelta > 0) ? DELTA_BULLISH :
                  (cumDelta < 0) ? DELTA_BEARISH  : DELTA_NEUTRAL;

      // Exhaustion: check if recent sub-window delta is fading
      int halfCount = count / 2;
      if(halfCount > 0)
      {
         double earlyDelta = 0, lateDelta = 0;
         for(int i = start; i < start + halfCount; i++)
            earlyDelta += GetTick(i).delta;
         for(int i = start + halfCount; i < m_tickCount; i++)
            lateDelta += GetTick(i).delta;

         // Exhaustion: same direction but late delta is < 30% of early delta
         bool sameDir = (earlyDelta > 0 && lateDelta > 0) || (earlyDelta < 0 && lateDelta < 0);
         snap.isExhausted = sameDir && (MathAbs(lateDelta) < 0.30 * MathAbs(earlyDelta));
      }

      return snap;
   }

   //── DETECT ABSORPTION ───────────────────────────────────────────
   // High volume + strong opposing delta → price stalls
   // Use AT a key level (PDH/PDL/liquidity zone)
   //
   // Absorption BUY signal:  Strong sell delta (bears pushing) BUT
   //                         price fails to break down → bulls absorbing
   // Absorption SELL signal: Strong buy delta (bulls pushing) BUT
   //                         price fails to break up → bears absorbing
   bool DetectAbsorption(const SDeltaSnapshot &snap,
                         bool  priceStalled,         // True if last N bars range < ATR * 0.5
                         int   direction)            // +1=looking for buy absorption, -1=sell
   {
      if(snap.totalVolume == 0) return false;

      // Volume must be a spike above average
      double volPerTick = (m_tickCount > 0) ? snap.totalVolume / m_tickCount : 0;
      bool isVolSpike = (volPerTick > m_avgTickVolume * m_absorptionVolumeThreshold);

      // For SELL setup (bears absorbing): buy delta dominant but price stalls/reverses
      // For BUY setup (bulls absorbing): sell delta dominant but price stalls/reverses
      bool opposingDelta = false;
      if(direction > 0) // looking for bullish absorption
         opposingDelta = (snap.cumulativeDelta < 0) && (snap.deltaStrength >= m_absorptionDeltaRatio);
      else              // looking for bearish absorption
         opposingDelta = (snap.cumulativeDelta > 0) && (snap.deltaStrength >= m_absorptionDeltaRatio);

      return (isVolSpike && opposingDelta && priceStalled);
   }

   //── DETECT IMBALANCE ────────────────────────────────────────────
   // One-sided delta surge → smart money aggressively filling
   bool DetectImbalance(const SDeltaSnapshot &snap, int direction)
   {
      if(!snap.isImbalanced) return false;
      if(direction > 0) return snap.bias == DELTA_BULLISH;
      if(direction < 0) return snap.bias == DELTA_BEARISH;
      return false;
   }

   //── DETECT EXHAUSTION ───────────────────────────────────────────
   // Delta weakens near a key level → move running out of steam
   bool DetectExhaustion(const SDeltaSnapshot &snap, int direction)
   {
      if(!snap.isExhausted) return false;
      // Exhaustion bearish: delta was pushing up but fading → sell setup
      if(direction < 0) return snap.cumulativeDelta > 0 && snap.isExhausted;
      // Exhaustion bullish: delta was pushing down but fading → buy setup
      if(direction > 0) return snap.cumulativeDelta < 0 && snap.isExhausted;
      return false;
   }

   //── GET RECENT VOLUME (for vol spike detection) ─────────────────
   double GetRecentVolume(int lookbackTicks)
   {
      double vol = 0;
      int count = MathMin(lookbackTicks, m_tickCount);
      int start = m_tickCount - count;
      for(int i = start; i < m_tickCount; i++)
         vol += (double)GetTick(i).volume;
      return vol;
   }

   //── TICK COUNT ACCESSOR ─────────────────────────────────────────
   int GetTickCount() { return m_tickCount; }
   
   //── AVERAGE VOLUME ACCESSOR ─────────────────────────────────────
   double GetAvgTickVolume() { return m_avgTickVolume; }

   //── RESET STATE ─────────────────────────────────────────────────
   void Reset()
   {
      m_tickHead   = 0;
      m_tickCount  = 0;
      m_lastBid    = 0;
      m_lastAsk    = 0;
      m_lastLast   = 0;
      m_volumeEMA  = 0;
   }
};

//+------------------------------------------------------------------+
//|  LIQUIDITY ZONE STRUCTURE                                        |
//|  Stores detected liquidity pools (PDH, PDL, EQH, EQL, etc.)    |
//+------------------------------------------------------------------+

struct SLiquidityZone
{
   double   level;          // Price level
   double   band;           // Tolerance band (e.g. 0.5 * ATR)
   bool     isBullSide;     // true = BSL (above price), false = SSL (below price)
   bool     swept;          // Has price violated this level?
   datetime detectedAt;     // When this zone was identified
   string   label;          // "PDH", "PDL", "ASH", "ASL", "EQH", "EQL"
   int      touchCount;     // Number of times price tested this level
};

//+------------------------------------------------------------------+
//|  LIQUIDITY ZONE MANAGER                                          |
//+------------------------------------------------------------------+

class CLiquidityZoneManager
{
private:
   SLiquidityZone m_zones[];
   int            m_zoneCount;
   int            m_maxZones;
   double         m_equalLevelTolerance; // Price tolerance for "equal" highs/lows

public:
   CLiquidityZoneManager(int maxZones = 20, double equalTol = 0.50)
   {
      m_maxZones             = maxZones;
      m_zoneCount            = 0;
      m_equalLevelTolerance  = equalTol;
      ArrayResize(m_zones, maxZones);
   }

   //── ADD ZONE ────────────────────────────────────────────────────
   void AddZone(double level, double band, bool isBullSide,
                string label, datetime detectedAt)
   {
      // Check for duplicate / existing zone
      for(int i = 0; i < m_zoneCount; i++)
      {
         if(MathAbs(m_zones[i].level - level) < band)
         {
            m_zones[i].touchCount++;
            return; // Zone already registered
         }
      }
      // Add new zone (FIFO if full)
      int idx = m_zoneCount < m_maxZones ? m_zoneCount : 0;
      if(m_zoneCount < m_maxZones) m_zoneCount++;

      m_zones[idx].level       = level;
      m_zones[idx].band        = band;
      m_zones[idx].isBullSide  = isBullSide;
      m_zones[idx].swept       = false;
      m_zones[idx].detectedAt  = detectedAt;
      m_zones[idx].label       = label;
      m_zones[idx].touchCount  = 1;
   }

   //── CHECK SWEEP ─────────────────────────────────────────────────
   // Returns true if price has swept (violated) any unswept zone
   // outZone is populated with the swept zone details
   bool CheckSweep(double high, double low, SLiquidityZone &outZone)
   {
      for(int i = 0; i < m_zoneCount; i++)
      {
         if(m_zones[i].swept) continue;
         
         // BSL sweep: price spikes above
         if(m_zones[i].isBullSide && high > m_zones[i].level)
         {
            m_zones[i].swept = true;
            outZone = m_zones[i];
            return true;
         }
         // SSL sweep: price spikes below
         if(!m_zones[i].isBullSide && low < m_zones[i].level)
         {
            m_zones[i].swept = true;
            outZone = m_zones[i];
            return true;
         }
      }
      return false;
   }

   //── NEAREST UNSWEPT ZONE ────────────────────────────────────────
   bool GetNearestZone(double price, bool wantBullSide, SLiquidityZone &outZone)
   {
      double minDist = DBL_MAX;
      int    bestIdx = -1;
      for(int i = 0; i < m_zoneCount; i++)
      {
         if(m_zones[i].swept) continue;
         if(m_zones[i].isBullSide != wantBullSide) continue;
         double dist = MathAbs(m_zones[i].level - price);
         if(dist < minDist) { minDist = dist; bestIdx = i; }
      }
      if(bestIdx < 0) return false;
      outZone = m_zones[bestIdx];
      return true;
   }

   //── RESET SWEPT FLAGS (e.g., at session start) ──────────────────
   void ResetSweptFlags()
   {
      for(int i = 0; i < m_zoneCount; i++)
         m_zones[i].swept = false;
   }

   //── CLEAR ALL ZONES ─────────────────────────────────────────────
   void Clear()
   {
      m_zoneCount = 0;
   }

   int Count() { return m_zoneCount; }
};

//+------------------------------------------------------------------+
//|  EXTERNAL ORDER FLOW API CONNECTOR (PLACEHOLDER / STUB)         |
//|                                                                  |
//|  TO INTEGRATE REAL ORDER FLOW (Bookmap, dxFeed, Sierra Chart):  |
//|                                                                  |
//|  Option A: Named Pipes                                           |
//|    - External process (Python/C#) reads Bookmap WebSocket       |
//|    - Writes delta data to a named pipe or shared memory file     |
//|    - MT5 reads the file via FileOpen()/FileRead()               |
//|                                                                  |
//|  Option B: DLL Integration                                       |
//|    - Compile a custom DLL that connects to dxFeed SDK           |
//|    - Import via #import in MQL5                                  |
//|    - #import "BookmapBridge.dll"                                 |
//|       double GetCumulativeDelta();                               |
//|       double GetVolumeAtPrice(double price);                     |
//|       bool   IsAbsorptionDetected();                             |
//|    #import                                                       |
//|                                                                  |
//|  Option C: ZeroMQ via MQL5 DLL                                   |
//|    - Use mql5zmq library                                         |
//|    - Subscribe to dxFeed/Bookmap streaming via ZMQ PULL socket  |
//+------------------------------------------------------------------+

struct SExternalOrderFlowData
{
   bool   isAvailable;         // True if external feed is connected
   double externalDelta;       // Cumulative delta from external source
   double volumeAtBid;         // Volume traded at bid (aggressive sellers)
   double volumeAtAsk;         // Volume traded at ask (aggressive buyers)
   bool   absorptionDetected;  // External source flagged absorption
   bool   imbalanceDetected;   // External source flagged imbalance
   string source;              // "BOOKMAP" | "DXFEED" | "SYNTHETIC"
};

class CExternalOrderFlowConnector
{
private:
   string m_filePath;          // File path for shared-memory bridge
   bool   m_isConnected;

public:
   CExternalOrderFlowConnector(string bridgeFilePath = "")
   {
      m_filePath    = bridgeFilePath;
      m_isConnected = false;
   }

   //── READ FROM FILE BRIDGE (e.g., Python → MT5) ──────────────────
   // The external process writes a JSON-like line to a temp file.
   // Format: "delta=1234.5,volBid=500,volAsk=800,abs=1,imb=0"
   bool ReadBridge(SExternalOrderFlowData &data)
   {
      data.isAvailable = false;
      data.source      = "SYNTHETIC"; // Fallback

      if(m_filePath == "") return false;

      int fh = FileOpen(m_filePath, FILE_READ | FILE_TXT | FILE_SHARE_READ | FILE_ANSI);
      if(fh == INVALID_HANDLE) return false;

      string line = FileReadString(fh);
      FileClose(fh);

      if(StringLen(line) < 5) return false;

      // Parse simple key=value pairs
      // "delta=1234.5,volBid=500.0,volAsk=800.0,abs=1,imb=0,source=BOOKMAP"
      string pairs[];
      int cnt = StringSplit(line, ',', pairs);
      for(int i = 0; i < cnt; i++)
      {
         string kv[];
         if(StringSplit(pairs[i], '=', kv) == 2)
         {
            string key = kv[0];
            string val = kv[1];
            if(key == "delta")    data.externalDelta       = StringToDouble(val);
            if(key == "volBid")   data.volumeAtBid         = StringToDouble(val);
            if(key == "volAsk")   data.volumeAtAsk         = StringToDouble(val);
            if(key == "abs")      data.absorptionDetected  = (StringToInteger(val) == 1);
            if(key == "imb")      data.imbalanceDetected   = (StringToInteger(val) == 1);
            if(key == "source")   data.source              = val;
         }
      }

      data.isAvailable = true;
      m_isConnected    = true;
      return true;
   }

   bool IsConnected() { return m_isConnected; }
};

#endif // ORDER_FLOW_MODULE_MQH
//+------------------------------------------------------------------+
